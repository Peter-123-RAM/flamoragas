
import uuid
from decimal import Decimal

from django.apps import apps
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Sum
from django.utils import timezone

from vendors.models import Vendor
from products.models import Product

class Order(models.Model):

    # --------------------------------------------------
    # ORDER STATUS
    # --------------------------------------------------

    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Pending'
        CONFIRMED = 'CONFIRMED', 'Confirmed'
        PROCESSING = 'PROCESSING', 'Processing'
        READY = 'READY', 'Ready for Delivery'
        COMPLETED = 'COMPLETED', 'Delivered'
        CANCELLED = 'CANCELLED', 'Cancelled'

    # --------------------------------------------------
    # PAYMENT STATUS
    # --------------------------------------------------

    class PaymentStatus(models.TextChoices):
        UNPAID = 'UNPAID', 'Unpaid'
        PENDING = 'PENDING', 'Payment Pending'
        PAID = 'PAID', 'Paid'
        FAILED = 'FAILED', 'Payment Failed'
        REFUNDED = 'REFUNDED', 'Refunded'

    # --------------------------------------------------
    # DELIVERY METHOD
    # --------------------------------------------------

    class DeliveryMethod(models.TextChoices):
        VENDOR = 'VENDOR', 'Vendor Delivery'
        RIDER = 'RIDER', 'Rider Delivery'

    # --------------------------------------------------
    # INTERNAL ORDER IDENTIFICATION
    # --------------------------------------------------

    # Preserve the existing UUID field.
    # Other applications may depend on this field.
    order_number = models.UUIDField(
        default=uuid.uuid4,
        unique=True,
        editable=False
    )

    # --------------------------------------------------
    # CUSTOMER-FACING ORDER REFERENCE
    # --------------------------------------------------

    # Example: FLM-20261222-A1B2C3D4
    #
    # Nullable temporarily to allow existing database
    # records to be populated through a data migration.
    #
    # New orders automatically receive a reference
    # when saved.

    public_reference = models.CharField(
        max_length=32,
        unique=True,
        null=True,
        blank=True,
        editable=False,
        db_index=False
    )

    # --------------------------------------------------
    # CUSTOMER AND VENDOR
    # --------------------------------------------------

    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='orders'
    )

    vendor = models.ForeignKey(
        Vendor,
        on_delete=models.PROTECT,
        related_name='orders'
    )

    # --------------------------------------------------
    # DELIVERY INFORMATION
    # --------------------------------------------------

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

    delivery_notes = models.TextField(
        blank=True
    )

    delivery_method = models.CharField(
        max_length=10,
        choices=DeliveryMethod.choices,
        default=DeliveryMethod.RIDER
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

    # --------------------------------------------------
    # DELIVERY COMPLETION INFORMATION
    # --------------------------------------------------

    delivered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='deliveries_confirmed'
    )

    delivered_at = models.DateTimeField(
        null=True,
        blank=True
    )

    # --------------------------------------------------
    # ORDER AMOUNTS
    # --------------------------------------------------

    subtotal = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal('0.00')
    )

    delivery_fee = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00')
    )

    total_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal('0.00')
    )

    # --------------------------------------------------
    # ORDER AND PAYMENT STATUS
    # --------------------------------------------------

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING
    )

    payment_status = models.CharField(
        max_length=20,
        choices=PaymentStatus.choices,
        default=PaymentStatus.UNPAID
    )

    # --------------------------------------------------
    # TIMESTAMPS
    # --------------------------------------------------

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )

    # --------------------------------------------------
    # MODEL SETTINGS
    # --------------------------------------------------

    class Meta:
        ordering = ['-created_at']

        indexes = [
            models.Index(
                fields=['customer', 'status']
            ),
            models.Index(
                fields=['vendor', 'status']
            ),
            models.Index(
                fields=['payment_status']
            ),
            models.Index(
                fields=['created_at']
            ),
        ]

        constraints = [
            models.CheckConstraint(
                condition=models.Q(subtotal__gte=0),
                name='order_subtotal_nonnegative'
            ),
            models.CheckConstraint(
                condition=models.Q(delivery_fee__gte=0),
                name='order_delivery_fee_nonnegative'
            ),
            models.CheckConstraint(
                condition=models.Q(total_amount__gte=0),
                name='order_total_nonnegative'
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(delivery_latitude__isnull=True) |
                    models.Q(
                        delivery_latitude__gte=Decimal('-90'),
                        delivery_latitude__lte=Decimal('90')
                    )
                ),
                name='order_latitude_valid'
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(delivery_longitude__isnull=True) |
                    models.Q(
                        delivery_longitude__gte=Decimal('-180'),
                        delivery_longitude__lte=Decimal('180')
                    )
                ),
                name='order_longitude_valid'
            ),
        ]

    # --------------------------------------------------
    # GENERATE PUBLIC ORDER REFERENCE
    # --------------------------------------------------

    @staticmethod
    def generate_public_reference():
        """
        Generate a customer-friendly order reference.

        Format:
            FLM-YYYYMMDD-XXXXXXXX

        The UUID suffix makes accidental collisions
        extremely unlikely. The database unique constraint
        protects reference uniqueness.
        """

        date_part = timezone.localdate().strftime('%Y%m%d')
        unique_part = uuid.uuid4().hex[:8].upper()

        return f'FLM-{date_part}-{unique_part}'

    # --------------------------------------------------
    # SAVE ORDER
    # --------------------------------------------------

    def save(self, *args, **kwargs):
        """
        Automatically generate a public reference for
        new orders and legacy orders that do not yet
        have one.

        Existing UUID order_number values remain unchanged.
        """

        if not self.public_reference:
            self.public_reference = self.generate_public_reference()

            update_fields = kwargs.get('update_fields')

            if update_fields is not None:
                kwargs['update_fields'] = (
                    set(update_fields) | {'public_reference'}
                )

        super().save(*args, **kwargs)

    # --------------------------------------------------
    # STRING REPRESENTATION
    # --------------------------------------------------

    def __str__(self):
        return (
            f"Order {self.public_reference}"
            if self.public_reference
            else f"Order {self.order_number}"
        )

    # --------------------------------------------------
    # DISPLAY REFERENCE
    # --------------------------------------------------

    @property
    def display_order_number(self):
        """
        Return the customer-facing reference.

        Falls back to the UUID for old records that have
        not yet been populated by the data migration.
        """

        return self.public_reference or str(self.order_number)

    # --------------------------------------------------
    # CALCULATE ORDER TOTAL
    # --------------------------------------------------

    def calculate_total(self):

        self.total_amount = (
            self.subtotal + self.delivery_fee
        )

        return self.total_amount

    # --------------------------------------------------
    # RECALCULATE SUBTOTAL FROM ORDER ITEMS
    # --------------------------------------------------

    def calculate_subtotal(self):
        """
        Calculate subtotal using saved order items.
        """

        result = self.items.aggregate(
            total=Sum('line_total')
        )

        self.subtotal = result['total'] or Decimal('0.00')

        return self.subtotal

    # --------------------------------------------------
    # SAVE ORDER TOTALS
    # --------------------------------------------------

    def update_totals(self, save=True):
        """
        Recalculate subtotal and total amount.
        """

        self.calculate_subtotal()
        self.calculate_total()

        if save and self.pk:
            self.save(
                update_fields=[
                    'subtotal',
                    'total_amount',
                    'updated_at'
                ]
            )

        return self.total_amount

    # --------------------------------------------------
    # DELIVERY HELPERS
    # --------------------------------------------------

    @property
    def is_paid(self):

        return (
            self.payment_status == self.PaymentStatus.PAID
        )

    @property
    def is_delivered(self):

        return self.status == self.Status.COMPLETED

    @property
    def has_delivery_location(self):

        return (
            self.delivery_latitude is not None
            and self.delivery_longitude is not None
        )

    @property
    def google_maps_url(self):
        """
        Generate a Google Maps destination link when
        customer coordinates are available.
        """

        if not self.has_delivery_location:
            return None

        return (
            'https://www.google.com/maps/dir/?api=1'
            f'&destination={self.delivery_latitude},'
            f'{self.delivery_longitude}'
        )

    # --------------------------------------------------
    # VALIDATE DELIVERY INFORMATION
    # --------------------------------------------------

    def clean(self):

        super().clean()

        if (
            self.delivery_latitude is None
        ) != (
            self.delivery_longitude is None
        ):

            raise ValidationError({
                'delivery_latitude': (
                    'Both delivery coordinates must be provided together.'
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

        if self.delivery_method == self.DeliveryMethod.RIDER:

            if self.delivered_by and self.delivered_by.role != 'RIDER':
                raise ValidationError({
                    'delivered_by': (
                        'The person recorded as delivering this order '
                        'must have the rider role.'
                    )
                })

    # --------------------------------------------------
    # MARK ORDER AS DELIVERED
    # --------------------------------------------------

    def mark_as_delivered(self, user):
        """
        Complete an order through its associated Delivery.

        This method deliberately does not deduct stock itself.

        Delivery.mark_as_delivered() is the central completion
        method responsible for:

        1. Verifying delivery authorization.
        2. Checking payment requirements.
        3. Confirming COD payment where applicable.
        4. Deducting product stock.
        5. Completing the order.
        6. Completing the delivery.

        This prevents order completion from bypassing
        the stock-management workflow.
        """

        if not self.pk:
            raise ValidationError(
                'An unsaved order cannot be delivered.'
            )

        if self.status == self.Status.CANCELLED:
            raise ValidationError(
                'A cancelled order cannot be delivered.'
            )

        if self.is_delivered:
            raise ValidationError(
                'This order has already been delivered.'
            )

        Delivery = apps.get_model(
            'deliveries',
            'Delivery'
        )

        try:
            delivery = Delivery.objects.get(
                order_id=self.pk
            )

        except Delivery.DoesNotExist:
            raise ValidationError(
                'This order has no associated delivery. '
                'It cannot be completed through the delivery workflow.'
            )

        # Delegate to the central delivery-completion method.
        delivery.mark_as_delivered(user)

        # Synchronise this Order instance with the database.
        self.refresh_from_db()

        return self

# ==================================================
# ORDER ITEMS
# ==================================================

class OrderItem(models.Model):

    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name='items'
    )

    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        related_name='order_items'
    )

    # Product information is copied into the order item
    # to preserve original purchase details.

    product_name = models.CharField(
        max_length=200
    )

    unit_price = models.DecimalField(
        max_digits=10,
        decimal_places=2
    )

    quantity = models.PositiveIntegerField()

    line_total = models.DecimalField(
        max_digits=12,
        decimal_places=2
    )

    # --------------------------------------------------
    # MODEL SETTINGS
    # --------------------------------------------------

    class Meta:
        ordering = ['id']

        constraints = [
            models.CheckConstraint(
                condition=models.Q(quantity__gt=0),
                name='order_item_quantity_positive'
            ),
            models.CheckConstraint(
                condition=models.Q(unit_price__gte=0),
                name='order_item_price_nonnegative'
            ),
            models.CheckConstraint(
                condition=models.Q(line_total__gte=0),
                name='order_item_total_nonnegative'
            ),
        ]

    # --------------------------------------------------
    # STRING REPRESENTATION
    # --------------------------------------------------

    def __str__(self):

        return f"{self.product_name} x {self.quantity}"

    # --------------------------------------------------
    # CALCULATE LINE TOTAL
    # --------------------------------------------------

    def calculate_line_total(self):

        return self.unit_price * self.quantity

    # --------------------------------------------------
    # VALIDATE ORDER ITEM
    # --------------------------------------------------

    def clean(self):

        super().clean()

        if self.quantity is not None and self.quantity <= 0:
            raise ValidationError({
                'quantity': 'Quantity must be greater than zero.'
            })

        if self.unit_price is not None and self.unit_price < 0:
            raise ValidationError({
                'unit_price': 'Unit price cannot be negative.'
            })

        if self.order_id and self.product_id:

            if self.order.vendor_id != self.product.vendor_id:
                raise ValidationError(
                    'The product must belong to the vendor '
                    'associated with this order.'
                )

    # --------------------------------------------------
    # SAVE ORDER ITEM
    # --------------------------------------------------

    def save(self, *args, **kwargs):

        self.line_total = self.calculate_line_total()

        # Validate the item before saving it.
        self.full_clean()

        # Ensure line_total is persisted when update_fields
        # is supplied by another part of the application.
        update_fields = kwargs.get('update_fields')

        if update_fields is not None:
            kwargs['update_fields'] = set(update_fields) | {
                'line_total'
            }

        super().save(*args, **kwargs)