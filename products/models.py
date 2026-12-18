
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

from vendors.models import Vendor


# ======================================================
# PRODUCT CATEGORIES
# ======================================================

class ProductCategory(models.Model):

    name = models.CharField(
        max_length=100,
        unique=True
    )

    description = models.TextField(
        blank=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    class Meta:
        verbose_name = 'Product Category'
        verbose_name_plural = 'Product Categories'
        ordering = ['name']

    def __str__(self):
        return self.name


# ======================================================
# PRODUCTS
# ======================================================

class Product(models.Model):

    class ProductType(models.TextChoices):
        REFILL = 'REFILL', 'Gas Refill'
        EXCHANGE = 'EXCHANGE', 'Cylinder Exchange'
        CYLINDER = 'CYLINDER', 'Complete Cylinder'
        ACCESSORY = 'ACCESSORY', 'Gas Accessory'

    # --------------------------------------------------
    # VENDOR WHO OWNS THE PRODUCT
    # --------------------------------------------------

    vendor = models.ForeignKey(
        Vendor,
        on_delete=models.CASCADE,
        related_name='products'
    )

    # --------------------------------------------------
    # PRODUCT CATEGORY
    # --------------------------------------------------

    category = models.ForeignKey(
        ProductCategory,
        on_delete=models.PROTECT,
        related_name='products'
    )

    # --------------------------------------------------
    # PRODUCT INFORMATION
    # --------------------------------------------------

    name = models.CharField(
        max_length=200
    )

    product_type = models.CharField(
        max_length=20,
        choices=ProductType.choices
    )

    brand = models.CharField(
        max_length=100,
        blank=True
    )

    cylinder_size = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        help_text='Cylinder size in kilograms, e.g. 6 or 13.'
    )

    description = models.TextField()

    # --------------------------------------------------
    # PRICE AND STOCK
    # --------------------------------------------------

    price = models.DecimalField(
        max_digits=10,
        decimal_places=2
    )

    stock_quantity = models.PositiveIntegerField(
        default=0
    )

    # --------------------------------------------------
    # PRODUCT IMAGE
    # --------------------------------------------------

    image = models.ImageField(
        upload_to='products/',
        blank=True,
        null=True
    )

    # --------------------------------------------------
    # PREFERRED DELIVERY RIDER
    # --------------------------------------------------

    preferred_rider = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='preferred_products',
        limit_choices_to={
            'role': 'RIDER',
            'is_active': True,
        },
        help_text=(
            'Select the rider who will normally deliver this product.'
        )
    )

    # --------------------------------------------------
    # AVAILABILITY
    # --------------------------------------------------

    is_available = models.BooleanField(
        default=True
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
        verbose_name = 'Product'
        verbose_name_plural = 'Products'

    # --------------------------------------------------
    # VALIDATION
    # --------------------------------------------------

    def clean(self):

        super().clean()

        if self.preferred_rider:

            if self.preferred_rider.role != 'RIDER':
                raise ValidationError({
                    'preferred_rider': (
                        'The selected user must have a rider account.'
                    )
                })

            if not self.preferred_rider.is_active:
                raise ValidationError({
                    'preferred_rider': (
                        'The selected rider account is inactive.'
                    )
                })

    # --------------------------------------------------
    # STRING REPRESENTATION
    # --------------------------------------------------

    def __str__(self):
        return self.name

    # --------------------------------------------------
    # PRODUCT PROPERTIES
    # --------------------------------------------------

    @property
    def in_stock(self):
        return (
            self.stock_quantity > 0
            and self.is_available
        )

    @property
    def has_delivery_rider(self):
        return (
            self.preferred_rider is not None
            and self.preferred_rider.is_active
            and self.preferred_rider.role == 'RIDER'
        )
