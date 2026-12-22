
import uuid
from decimal import Decimal

from django.apps import apps
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils import timezone

from orders.models import Order, OrderItem
from products.models import Product


class Delivery(models.Model):

    # -----------------------------------------------------
    # DELIVERY STATUSES
    # -----------------------------------------------------

    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Pending'
        ASSIGNED = 'ASSIGNED', 'Assigned'
        PICKED_UP = 'PICKED_UP', 'Picked Up'
        IN_TRANSIT = 'IN_TRANSIT', 'In Transit'
        DELIVERED = 'DELIVERED', 'Delivered'
        FAILED = 'FAILED', 'Failed'
        CANCELLED = 'CANCELLED', 'Cancelled'

    # -----------------------------------------------------
    # DELIVERY IDENTIFICATION
    # -----------------------------------------------------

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

    # Preserve the original UUID tracking number.
    tracking_number = models.UUIDField(
        default=uuid.uuid4,
        unique=True,
        editable=False
    )

    # Customer-facing delivery reference.
    # Example: DLV-20261222-A1B2C3D4
    delivery_reference = models.CharField(
        max_length=32,
        unique=True,
        null=True,
        blank=True,
        editable=False
    )

    # Customer-facing tracking reference.
    # Example: TRK-20261222-E5F6G7H8
    tracking_reference = models.CharField(
        max_length=32,
        unique=True,
        null=True,
        blank=True,
        editable=False
    )

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING
    )

    # -----------------------------------------------------
    # PICKUP AND RECIPIENT INFORMATION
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
    # CUSTOMER GPS LOCATION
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

    failure_reason = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # -----------------------------------------------------
    # MODEL OPTIONS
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
    # REFERENCE GENERATION
    # -----------------------------------------------------

    @staticmethod
    def _generate_reference(prefix):
        """
        Generate a readable delivery reference.

        Examples:
            DLV-20261222-A1B2C3D4
            TRK-20261222-E5F6G7H8

        UUID suffixes make accidental collisions
        extremely unlikely. Database unique constraints
        provide an additional uniqueness safeguard.
        """

        date_part = timezone.localdate().strftime('%Y%m%d')
        unique_part = uuid.uuid4().hex[:8].upper()

        return f'{prefix}-{date_part}-{unique_part}'

    @classmethod
    def generate_delivery_reference(cls):
        return cls._generate_reference('DLV')

    @classmethod
    def generate_tracking_reference(cls):
        return cls._generate_reference('TRK')

    # -----------------------------------------------------
    # SAVE DELIVERY
    # -----------------------------------------------------

    def save(self, *args, **kwargs):
        """
        Generate readable references automatically.

        Existing UUID fields remain unchanged.

        Also populate delivery information from the
        associated order when the corresponding delivery
        fields have not been provided.
        """

        generated_fields = set()

        if not self.delivery_reference:
            self.delivery_reference = (
                self.generate_delivery_reference()
            )
            generated_fields.add('delivery_reference')

        if not self.tracking_reference:
            self.tracking_reference = (
                self.generate_tracking_reference()
            )
            generated_fields.add('tracking_reference')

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

        update_fields = kwargs.get('update_fields')

        if update_fields is not None and generated_fields:
            kwargs['update_fields'] = (
                set(update_fields) | generated_fields
            )

        super().save(*args, **kwargs)

    # -----------------------------------------------------
    # DISPLAY REFERENCES
    # -----------------------------------------------------

    @property
    def display_delivery_reference(self):
        """
        Customer-facing delivery identifier.
        """

        return (
            self.delivery_reference
            or str(self.tracking_number)
        )

    @property
    def display_tracking_reference(self):
        """
        Customer-facing tracking identifier.

        Falls back to the original UUID for records
        not yet populated by the data migration.
        """

        return (
            self.tracking_reference
            or str(self.tracking_number)
        )

    # -----------------------------------------------------
    # PAYMENT HELPERS
    # -----------------------------------------------------

    def has_pending_cod_payment(self):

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
    # DELIVERY STATUS HELPERS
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
    # DEDUCT PRODUCT STOCK
    # -----------------------------------------------------

    @staticmethod
    def deduct_order_stock(order):
        """
        Deduct ordered quantities only after successful delivery.

        This method must execute inside the transaction that
        completes the delivery.

        It locks products in ascending primary-key order,
        validates every product, and only then deducts stock.

        If validation fails, the surrounding transaction rolls back.
        """

        # Lock order items so their quantities cannot be changed
        # while the stock deduction is being processed.
        order_items = list(
            OrderItem.objects.select_for_update().filter(
                order_id=order.pk
            ).values(
                'product_id',
                'quantity'
            )
        )

        if not order_items:
            raise ValidationError(
                'This order has no items. Product stock cannot be deducted.'
            )

        # Aggregate quantities for repeated products.
        required_stock = {}

        for item in order_items:

            product_id = item['product_id']
            quantity = item['quantity']

            if not quantity or quantity <= 0:
                raise ValidationError(
                    'An order contains an invalid product quantity.'
                )

            required_stock[product_id] = (
                required_stock.get(product_id, 0) + quantity
            )

        product_ids = sorted(required_stock.keys())

        # Lock all products in a consistent order.
        locked_products = list(
            Product.objects.select_for_update().filter(
                pk__in=product_ids
            ).order_by('pk')
        )

        products_by_id = {
            product.pk: product
            for product in locked_products
        }

        # Ensure every ordered product still exists.
        if len(products_by_id) != len(product_ids):
            raise ValidationError(
                'One or more products in this order could not be found.'
            )

        # Validate all products before deducting anything.
        for product_id, quantity in required_stock.items():

            product = products_by_id[product_id]

            if product.vendor_id != order.vendor_id:
                raise ValidationError(
                    f'{product.name} does not belong to the vendor '
                    'associated with this order.'
                )

            if product.stock_quantity < quantity:
                raise ValidationError(
                    f'Insufficient stock for {product.name}. '
                    f'Available: {product.stock_quantity}; '
                    f'Required: {quantity}.'
                )

        # All products passed validation.
        # Now deduct their ordered quantities.
        for product_id, quantity in required_stock.items():

            product = products_by_id[product_id]

            product.stock_quantity -= quantity

            product.save(update_fields=[
                'stock_quantity',
                'updated_at',
            ])

    # -----------------------------------------------------
    # ASSIGN RIDER
    # -----------------------------------------------------

    @transaction.atomic
    def assign_rider(self, rider):

        delivery = Delivery.objects.select_for_update().select_related(
            'order'
        ).get(pk=self.pk)

        if delivery.status in [
            self.Status.DELIVERED,
            self.Status.FAILED,
            self.Status.CANCELLED,
        ]:
            raise ValidationError(
                'This delivery can no longer be assigned.'
            )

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

        # Synchronise the original instance.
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
    # CONFIRM DELIVERY AND DEDUCT STOCK
    # -----------------------------------------------------

    @transaction.atomic
    def mark_as_delivered(self, user):
        """
        Confirm successful delivery.

        Stock is deducted only here, after authorization and payment
        validation. Delivery completion, stock deduction, COD payment,
        and order completion share one atomic transaction.
        """

        # Lock delivery to prevent simultaneous completion requests.
        delivery = Delivery.objects.select_for_update().select_related(
            'order',
            'order__vendor'
        ).get(pk=self.pk)

        # Lock the associated order.
        order = Order.objects.select_for_update().get(
            pk=delivery.order_id
        )

        # Prevent duplicate deductions and terminal-state changes.
        if delivery.status in [
            self.Status.DELIVERED,
            self.Status.FAILED,
            self.Status.CANCELLED,
        ]:
            raise ValidationError(
                'This delivery cannot be completed again.'
            )

        if order.status == Order.Status.CANCELLED:
            raise ValidationError(
                'A cancelled order cannot be marked as delivered.'
            )

        # -------------------------------------------------
        # VERIFY DELIVERY AUTHORITY
        # -------------------------------------------------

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
        # VERIFY PAYMENT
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

            # Confirm COD payment after successful delivery.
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

        # -------------------------------------------------
        # DEDUCT ORDERED PRODUCT QUANTITIES
        # -------------------------------------------------

        # This is the only point where physical product stock
        # is deducted for a successfully delivered order.
        #
        # If stock validation fails, the transaction also rolls
        # back the COD payment update above.

        self.deduct_order_stock(order)

        # -------------------------------------------------
        # COMPLETE ORDER
        # -------------------------------------------------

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

        # -------------------------------------------------
        # COMPLETE DELIVERY
        # -------------------------------------------------

        delivery.order = order
        delivery.status = self.Status.DELIVERED
        delivery.delivered_at = now

        delivery.full_clean()

        delivery.save(update_fields=[
            'status',
            'delivered_at',
            'updated_at',
        ])

        # Synchronise the original instance.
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
            self.Status.FAILED,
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
            f"Delivery {self.display_delivery_reference} "
            f"- Order {self.order.display_order_number}"
        )
