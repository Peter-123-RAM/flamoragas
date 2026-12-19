
import uuid
from decimal import Decimal

from django.apps import apps
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils import timezone

from orders.models import Order


class Delivery(models.Model):

    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Pending'
        ASSIGNED = 'ASSIGNED', 'Assigned'
        PICKED_UP = 'PICKED_UP', 'Picked Up'
        IN_TRANSIT = 'IN_TRANSIT', 'In Transit'
        DELIVERED = 'DELIVERED', 'Delivered'
        FAILED = 'FAILED', 'Failed'
        CANCELLED = 'CANCELLED', 'Cancelled'

    order = models.OneToOneField(
        Order,
        on_delete=models.PROTECT,
        related_name='delivery'
    )

    rider = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='assigned_deliveries',
        null=True,
        blank=True,
        limit_choices_to={'role': 'RIDER'}
    )

    tracking_number = models.UUIDField(
        default=uuid.uuid4,
        unique=True,
        editable=False
    )

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING
    )

    pickup_address = models.CharField(
        max_length=255,
        blank=True
    )

    recipient_name = models.CharField(max_length=150)
    delivery_phone = models.CharField(max_length=20)
    delivery_address = models.CharField(max_length=255)

    delivery_town = models.CharField(
        max_length=100,
        default='Kisii'
    )

    delivery_latitude = models.DecimalField(
        max_digits=9,
        decimal_places=6,
        null=True,
        blank=True
    )

    delivery_longitude = models.DecimalField(
        max_digits=9,
        decimal_places=6,
        null=True,
        blank=True
    )

    assigned_at = models.DateTimeField(null=True, blank=True)
    picked_up_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)

    failure_reason = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

        verbose_name = 'Delivery'
        verbose_name_plural = 'Deliveries'

        indexes = [
            models.Index(
                fields=['status', 'created_at'],
                name='delivery_status_date_idx'
            ),
            models.Index(
                fields=['rider', 'status'],
                name='delivery_rider_status_idx'
            ),
        ]

    # -----------------------------------------------------
    # PAYMENT HELPERS
    # -----------------------------------------------------

    def has_pending_cod_payment(self):
        """
        Check whether this order has a pending Cash on Delivery
        payment record.

        COD can proceed before payment, but M-Pesa cannot.
        """

        if not self.order_id:
            return False

        Payment = apps.get_model('payments', 'Payment')

        return Payment.objects.filter(
            order_id=self.order_id,
            method='COD',
            status__in=['INITIATED', 'PENDING']
        ).exists()

    @property
    def is_paid(self):
        return (
            self.order.payment_status
            == Order.PaymentStatus.PAID
        )

    @property
    def is_cod(self):
        Payment = apps.get_model('payments', 'Payment')

        return Payment.objects.filter(
            order_id=self.order_id,
            method='COD'
        ).exists()

    @property
    def can_proceed(self):
        """
        M-Pesa requires verified payment.
        COD can proceed while its payment is pending.
        """

        return (
            self.is_paid
            or self.has_pending_cod_payment()
        )

    @property
    def can_be_delivered(self):
        return (
            self.can_proceed
            and self.status not in [
                self.Status.DELIVERED,
                self.Status.FAILED,
                self.Status.CANCELLED,
            ]
        )

    # -----------------------------------------------------
    # DELIVERY METHOD
    # -----------------------------------------------------

    @property
    def delivery_method(self):
        return getattr(
            self.order,
            'delivery_method',
            'RIDER'
        )

    @property
    def is_vendor_delivery(self):
        return self.delivery_method == 'VENDOR'

    @property
    def is_rider_delivery(self):
        return self.delivery_method == 'RIDER'

    # -----------------------------------------------------
    # DELIVERY STATUS
    # -----------------------------------------------------

    @property
    def is_completed(self):
        return self.status == self.Status.DELIVERED

    @property
    def is_assigned(self):
        return (
            self.status in [
                self.Status.ASSIGNED,
                self.Status.PICKED_UP,
                self.Status.IN_TRANSIT,
            ]
            and self.rider_id is not None
        )

    @property
    def has_selected_rider(self):
        return self.rider_id is not None

    @property
    def is_pending(self):
        return self.status == self.Status.PENDING

    @property
    def is_in_transit(self):
        return self.status == self.Status.IN_TRANSIT

    @property
    def is_failed(self):
        return self.status == self.Status.FAILED

    # -----------------------------------------------------
    # GPS AND NAVIGATION
    # -----------------------------------------------------

    @property
    def has_delivery_location(self):
        return (
            self.delivery_latitude is not None
            and self.delivery_longitude is not None
        )

    @property
    def google_maps_url(self):
        if not self.has_delivery_location:
            return None

        return (
            'https://www.google.com/maps/search/?api=1&query='
            f'{self.delivery_latitude},{self.delivery_longitude}'
        )

    # -----------------------------------------------------
    # VALIDATION
    # -----------------------------------------------------

    def clean(self):
        super().clean()

        if not self.order_id:
            return

        if self.rider:
            if self.rider.role != 'RIDER':
                raise ValidationError({
                    'rider': (
                        'Only registered users with the RIDER role '
                        'can be assigned deliveries.'
                    )
                })

            if not self.rider.is_active:
                raise ValidationError({
                    'rider': 'The selected rider account is inactive.'
                })

            if not self.is_rider_delivery:
                raise ValidationError({
                    'rider': (
                        'A rider can only be selected when '
                        'Rider Delivery is selected.'
                    )
                })

        if self.status in [
            self.Status.ASSIGNED,
            self.Status.PICKED_UP,
            self.Status.IN_TRANSIT,
        ]:
            if self.is_rider_delivery and not self.rider_id:
                raise ValidationError({
                    'rider': 'A rider must be selected for this delivery.'
                })

        if self.status in [
            self.Status.ASSIGNED,
            self.Status.PICKED_UP,
            self.Status.IN_TRANSIT,
            self.Status.DELIVERED,
        ]:
            if not self.is_paid and not self.has_pending_cod_payment():
                raise ValidationError({
                    'status': (
                        'This order must have verified M-Pesa payment '
                        'or a valid pending Cash on Delivery payment.'
                    )
                })

        if (
            self.delivery_latitude is None
        ) != (
            self.delivery_longitude is None
        ):
            raise ValidationError({
                'delivery_latitude': (
                    'Both destination GPS coordinates '
                    'must be provided together.'
                )
            })

        if self.delivery_latitude is not None:
            if not Decimal('-90') <= self.delivery_latitude <= Decimal('90'):
                raise ValidationError({
                    'delivery_latitude': (
                        'Latitude must be between -90 and 90.'
                    )
                })

        if self.delivery_longitude is not None:
            if not Decimal('-180') <= self.delivery_longitude <= Decimal('180'):
                raise ValidationError({
                    'delivery_longitude': (
                        'Longitude must be between -180 and 180.'
                    )
                })

    # -----------------------------------------------------
    # AUTOMATIC ORDER INFORMATION
    # -----------------------------------------------------

    def save(self, *args, **kwargs):

        if self.order_id:
            order = self.order

            if not self.pickup_address:
                self.pickup_address = (
                    getattr(order.vendor, 'address', '') or ''
                )

            if not self.recipient_name:
                self.recipient_name = order.recipient_name

            if not self.delivery_phone:
                self.delivery_phone = order.delivery_phone

            if not self.delivery_address:
                self.delivery_address = order.delivery_address

            if not self.delivery_town:
                self.delivery_town = order.delivery_town

            if self.delivery_latitude is None:
                self.delivery_latitude = getattr(
                    order,
                    'delivery_latitude',
                    None
                )

            if self.delivery_longitude is None:
                self.delivery_longitude = getattr(
                    order,
                    'delivery_longitude',
                    None
                )

        super().save(*args, **kwargs)

    # -----------------------------------------------------
    # ASSIGN RIDER
    # -----------------------------------------------------

    @transaction.atomic
    def assign_rider(self, rider):

        delivery = Delivery.objects.select_for_update().select_related(
            'order'
        ).get(pk=self.pk)

        if not delivery.can_proceed:
            raise ValidationError(
                'This order requires verified M-Pesa payment '
                'or a valid Cash on Delivery payment.'
            )

        if delivery.is_vendor_delivery:
            raise ValidationError(
                'This order uses Vendor Delivery, not Rider Delivery.'
            )

        if not rider:
            raise ValidationError('Please select a valid rider.')

        rider_model = delivery._meta.get_field(
            'rider'
        ).remote_field.model

        valid_rider = rider_model.objects.select_for_update().filter(
            pk=rider.pk,
            role='RIDER',
            is_active=True
        ).first()

        if not valid_rider:
            raise ValidationError(
                'The selected rider is invalid or inactive.'
            )

        if delivery.status in [
            self.Status.DELIVERED,
            self.Status.FAILED,
            self.Status.CANCELLED,
        ]:
            raise ValidationError(
                'This delivery can no longer be assigned.'
            )

        delivery.rider = valid_rider
        delivery.status = self.Status.ASSIGNED

        if not delivery.assigned_at:
            delivery.assigned_at = timezone.now()

        delivery.full_clean()

        delivery.save(update_fields=[
            'rider',
            'status',
            'assigned_at',
            'updated_at',
        ])

        self.rider = delivery.rider
        self.status = delivery.status
        self.assigned_at = delivery.assigned_at

    # -----------------------------------------------------
    # RIDER CONFIRMS PICKUP
    # -----------------------------------------------------

    @transaction.atomic
    def mark_as_picked_up(self):

        delivery = Delivery.objects.select_for_update().select_related(
            'order'
        ).get(pk=self.pk)

        if not delivery.can_proceed:
            raise ValidationError(
                'This order cannot proceed until payment requirements '
                'are satisfied.'
            )

        if not delivery.rider_id:
            raise ValidationError(
                'A rider must be assigned before pickup.'
            )

        if delivery.status != self.Status.ASSIGNED:
            raise ValidationError(
                'Only assigned deliveries can be picked up.'
            )

        delivery.status = self.Status.PICKED_UP
        delivery.picked_up_at = timezone.now()

        delivery.full_clean()

        delivery.save(update_fields=[
            'status',
            'picked_up_at',
            'updated_at',
        ])

        self.status = delivery.status
        self.picked_up_at = delivery.picked_up_at

    # -----------------------------------------------------
    # RIDER STARTS DELIVERY
    # -----------------------------------------------------

    @transaction.atomic
    def mark_as_in_transit(self):

        delivery = Delivery.objects.select_for_update().select_related(
            'order'
        ).get(pk=self.pk)

        if not delivery.can_proceed:
            raise ValidationError(
                'This order cannot proceed until payment requirements '
                'are satisfied.'
            )

        if delivery.status != self.Status.PICKED_UP:
            raise ValidationError(
                'The order must be picked up before transit.'
            )

        delivery.status = self.Status.IN_TRANSIT

        delivery.full_clean()

        delivery.save(update_fields=[
            'status',
            'updated_at',
        ])

        self.status = delivery.status

    # -----------------------------------------------------
    # CONFIRM DELIVERY
    # -----------------------------------------------------

    @transaction.atomic
    def mark_as_delivered(self, user):

        delivery = Delivery.objects.select_for_update().select_related(
            'order',
            'order__vendor'
        ).get(pk=self.pk)

        order = Order.objects.select_for_update().get(
            pk=delivery.order_id
        )

        if delivery.status in [
            self.Status.DELIVERED,
            self.Status.FAILED,
            self.Status.CANCELLED,
        ]:
            raise ValidationError(
                'This delivery cannot be completed again.'
            )

        if delivery.is_rider_delivery:

            if delivery.rider_id != user.pk:
                raise ValidationError(
                    'Only the assigned rider can confirm this delivery.'
                )

            if delivery.status != self.Status.IN_TRANSIT:
                raise ValidationError(
                    'The rider must mark the order as in transit '
                    'before confirming delivery.'
                )

        elif delivery.is_vendor_delivery:

            if order.vendor.owner_id != user.pk:
                raise ValidationError(
                    'Only the vendor responsible for this order '
                    'can confirm vendor delivery.'
                )

        else:
            raise ValidationError('Invalid delivery method.')

        # -------------------------------------------------
        # CASH ON DELIVERY PAYMENT CONFIRMATION
        # -------------------------------------------------

        if order.payment_status != Order.PaymentStatus.PAID:

            Payment = apps.get_model('payments', 'Payment')

            cod_payment = Payment.objects.select_for_update().filter(
                order_id=order.pk,
                method='COD',
                status__in=['INITIATED', 'PENDING']
            ).first()

            if not cod_payment:
                raise ValidationError(
                    'This order has no valid pending Cash on Delivery '
                    'payment. Unpaid M-Pesa orders cannot be delivered.'
                )

            # Record cash collection at customer handover.
            cod_payment.status = 'SUCCESS'
            cod_payment.paid_at = timezone.now()
            cod_payment.result_description = (
                'Cash collected by the assigned delivery person '
                'upon successful delivery.'
            )

            cod_payment.save(update_fields=[
                'status',
                'paid_at',
                'result_description',
                'updated_at',
            ])

            order.payment_status = Order.PaymentStatus.PAID

        now = timezone.now()

        order.status = Order.Status.COMPLETED
        order.delivered_by = user
        order.delivered_at = now

        order.save(update_fields=[
            'payment_status',
            'status',
            'delivered_by',
            'delivered_at',
            'updated_at',
        ])

        delivery.order = order
        delivery.status = self.Status.DELIVERED
        delivery.delivered_at = now

        delivery.full_clean()

        delivery.save(update_fields=[
            'status',
            'delivered_at',
            'updated_at',
        ])

        self.status = delivery.status
        self.delivered_at = delivery.delivered_at

    # -----------------------------------------------------
    # MARK DELIVERY AS FAILED
    # -----------------------------------------------------

    @transaction.atomic
    def mark_as_failed(self, reason):

        delivery = Delivery.objects.select_for_update().get(
            pk=self.pk
        )

        if delivery.status in [
            self.Status.DELIVERED,
            self.Status.CANCELLED,
        ]:
            raise ValidationError(
                'This delivery cannot be marked as failed.'
            )

        reason = (reason or '').strip()

        if not reason:
            raise ValidationError(
                'Please provide a reason for the failed delivery.'
            )

        delivery.status = self.Status.FAILED
        delivery.failure_reason = reason

        delivery.save(update_fields=[
            'status',
            'failure_reason',
            'updated_at',
        ])

        self.status = delivery.status
        self.failure_reason = delivery.failure_reason

    # -----------------------------------------------------
    # CANCEL DELIVERY
    # -----------------------------------------------------

    @transaction.atomic
    def cancel_delivery(self):

        delivery = Delivery.objects.select_for_update().get(
            pk=self.pk
        )

        if delivery.status in [
            self.Status.DELIVERED,
            self.Status.FAILED,
            self.Status.CANCELLED,
        ]:
            raise ValidationError(
                'This delivery can no longer be cancelled.'
            )

        delivery.status = self.Status.CANCELLED

        delivery.save(update_fields=[
            'status',
            'updated_at',
        ])

        self.status = delivery.status

    # -----------------------------------------------------
    # STRING REPRESENTATION
    # -----------------------------------------------------

    def __str__(self):
        return (
            f"Delivery {self.tracking_number} "
            f"- Order {self.order.order_number}"
        )
