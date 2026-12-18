
import uuid

from decimal import Decimal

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

    # -----------------------------------------------------
    # RELATED ORDER
    # -----------------------------------------------------

    order = models.OneToOneField(
        Order,
        on_delete=models.PROTECT,
        related_name='delivery'
    )

    # -----------------------------------------------------
    # ASSIGNED RIDER
    # -----------------------------------------------------

    rider = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='assigned_deliveries',
        null=True,
        blank=True,
        limit_choices_to={'role': 'RIDER'}
    )

    # -----------------------------------------------------
    # TRACKING NUMBER
    # -----------------------------------------------------

    tracking_number = models.UUIDField(
        default=uuid.uuid4,
        unique=True,
        editable=False
    )

    # -----------------------------------------------------
    # DELIVERY STATUS
    # -----------------------------------------------------

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING
    )

    # -----------------------------------------------------
    # DELIVERY ADDRESSES
    # -----------------------------------------------------

    pickup_address = models.CharField(
        max_length=255,
        blank=True
    )

    recipient_name = models.CharField(
        max_length=150
    )

    delivery_phone = models.CharField(
        max_length=20
    )

    delivery_address = models.CharField(
        max_length=255
    )

    delivery_town = models.CharField(
        max_length=100,
        default='Kisii'
    )

    # -----------------------------------------------------
    # CUSTOMER DESTINATION GPS COORDINATES
    # -----------------------------------------------------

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

    # -----------------------------------------------------
    # DELIVERY TIMESTAMPS
    # -----------------------------------------------------

    assigned_at = models.DateTimeField(
        null=True,
        blank=True
    )

    picked_up_at = models.DateTimeField(
        null=True,
        blank=True
    )

    delivered_at = models.DateTimeField(
        null=True,
        blank=True
    )

    # -----------------------------------------------------
    # DELIVERY FAILURE INFORMATION
    # -----------------------------------------------------

    failure_reason = models.TextField(
        blank=True
    )

    # -----------------------------------------------------
    # RECORD TIMESTAMPS
    # -----------------------------------------------------

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )

    # -----------------------------------------------------
    # MODEL SETTINGS
    # -----------------------------------------------------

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
    # VALIDATION
    # -----------------------------------------------------

    def clean(self):
        super().clean()

        if self.rider and self.rider.role != 'RIDER':
            raise ValidationError({
                'rider': (
                    'Only registered users with the RIDER role '
                    'can be assigned deliveries.'
                )
            })

        if self.rider and self.order_id:
            delivery_method = getattr(
                self.order,
                'delivery_method',
                'RIDER'
            )

            if delivery_method != 'RIDER':
                raise ValidationError({
                    'rider': (
                        'A rider can only be assigned when '
                        'Rider Delivery is selected.'
                    )
                })

        # Both GPS coordinates must be supplied together.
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

        # Validate latitude.
        if self.delivery_latitude is not None:
            if not Decimal('-90') <= self.delivery_latitude <= Decimal('90'):
                raise ValidationError({
                    'delivery_latitude': (
                        'Latitude must be between -90 and 90.'
                    )
                })

        # Validate longitude.
        if self.delivery_longitude is not None:
            if not Decimal('-180') <= self.delivery_longitude <= Decimal('180'):
                raise ValidationError({
                    'delivery_longitude': (
                        'Longitude must be between -180 and 180.'
                    )
                })

        # An unpaid order cannot be marked as delivered.
        if self.status == self.Status.DELIVERED:

            if not self.order_id:
                raise ValidationError(
                    'A delivery must have an associated order.'
                )

            if self.order.payment_status != Order.PaymentStatus.PAID:
                raise ValidationError({
                    'status': (
                        'This order must be fully paid before '
                        'delivery can be confirmed.'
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

            # Copy GPS coordinates from the Order when available.
            # This also allows the model to work if the Order
            # coordinates have not yet been added.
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
        """
        Return a Google Maps destination link for the rider.

        Returns None when the customer did not provide GPS
        coordinates.
        """

        if not self.has_delivery_location:
            return None

        return (
            'https://www.google.com/maps/search/?api=1&query='
            f'{self.delivery_latitude},{self.delivery_longitude}'
        )

    # -----------------------------------------------------
    # PAYMENT CHECKS
    # -----------------------------------------------------

    @property
    def is_paid(self):
        return (
            self.order.payment_status
            == Order.PaymentStatus.PAID
        )

    @property
    def can_be_delivered(self):
        return (
            self.is_paid
            and self.status not in [
                self.Status.DELIVERED,
                self.Status.FAILED,
                self.Status.CANCELLED,
            ]
        )

    # -----------------------------------------------------
    # DELIVERY STATUS CHECKS
    # -----------------------------------------------------

    @property
    def is_completed(self):
        return self.status == self.Status.DELIVERED

    @property
    def is_assigned(self):
        return self.rider is not None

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
    # ASSIGN RIDER
    # -----------------------------------------------------

    @transaction.atomic
    def assign_rider(self, rider):

        # Lock this delivery while assigning a rider.
        delivery = Delivery.objects.select_for_update().select_related(
            'order'
        ).get(pk=self.pk)

        if not delivery.is_paid:
            raise ValidationError(
                'You cannot assign a rider to an unpaid order.'
            )

        if delivery.is_vendor_delivery:
            raise ValidationError(
                'This order uses Vendor Delivery, not Rider Delivery.'
            )

        if not rider or rider.role != 'RIDER':
            raise ValidationError(
                'Only registered riders can be assigned.'
            )

        if delivery.status in [
            self.Status.DELIVERED,
            self.Status.FAILED,
            self.Status.CANCELLED,
        ]:
            raise ValidationError(
                'This delivery can no longer be assigned.'
            )

        delivery.rider = rider
        delivery.status = self.Status.ASSIGNED
        delivery.assigned_at = timezone.now()

        delivery.full_clean()

        delivery.save(update_fields=[
            'rider',
            'status',
            'assigned_at',
            'updated_at',
        ])

        # Keep the current Python object synchronized.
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

        if not delivery.is_paid:
            raise ValidationError(
                'This order must be paid before pickup.'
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

        delivery = Delivery.objects.select_for_update().get(
            pk=self.pk
        )

        if delivery.status != self.Status.PICKED_UP:
            raise ValidationError(
                'The order must be picked up before transit.'
            )

        delivery.status = self.Status.IN_TRANSIT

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

        if order.payment_status != Order.PaymentStatus.PAID:
            raise ValidationError(
                'Delivery cannot be confirmed because payment '
                'has not been completed.'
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
            raise ValidationError(
                'Invalid delivery method.'
            )

        now = timezone.now()

        delivery.status = self.Status.DELIVERED
        delivery.delivered_at = now

        delivery.save(update_fields=[
            'status',
            'delivered_at',
            'updated_at',
        ])

        order.status = Order.Status.COMPLETED
        order.delivered_by = user
        order.delivered_at = now

        order.save(update_fields=[
            'status',
            'delivered_by',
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
    # STRING REPRESENTATION
    # -----------------------------------------------------

    def __str__(self):
        return (
            f"Delivery {self.tracking_number} "
            f"- Order {self.order.order_number}"
        )
