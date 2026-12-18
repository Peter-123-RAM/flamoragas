
from django.contrib.auth.models import AbstractUser, UserManager
from django.db import models


# =========================================================
# CUSTOM USER MANAGER
# =========================================================

class GasLinkUserManager(UserManager):

    def create_superuser(
        self,
        username,
        email=None,
        password=None,
        **extra_fields
    ):
        extra_fields.setdefault('role', 'ADMIN')
        extra_fields.setdefault('is_staff', True)
        extra_fields.setdefault('is_superuser', True)
        extra_fields.setdefault('is_active', True)

        if extra_fields.get('is_staff') is not True:
            raise ValueError('Superuser must have is_staff=True.')

        if extra_fields.get('is_superuser') is not True:
            raise ValueError('Superuser must have is_superuser=True.')

        return super().create_superuser(
            username,
            email,
            password,
            **extra_fields
        )


# =========================================================
# CUSTOM USER MODEL
# =========================================================

class User(AbstractUser):

    class Role(models.TextChoices):
        CUSTOMER = 'CUSTOMER', 'Customer'
        VENDOR = 'VENDOR', 'Vendor'
        RIDER = 'RIDER', 'Rider'
        ADMIN = 'ADMIN', 'Administrator'

    # User role
    role = models.CharField(
        max_length=20,
        choices=Role.choices,
        default=Role.CUSTOMER
    )

    # Contact information
    phone_number = models.CharField(
        max_length=20,
        blank=True
    )

    # User address
    address = models.CharField(
        max_length=255,
        blank=True
    )

    city = models.CharField(
        max_length=100,
        default='Kisii',
        blank=True
    )

    # Last profile update
    date_updated = models.DateTimeField(
        auto_now=True
    )

    objects = GasLinkUserManager()

    # =====================================================
    # USER PROPERTIES
    # =====================================================

    @property
    def full_name(self):
        return self.get_full_name() or self.username

    @property
    def is_admin_user(self):
        return (
            self.is_superuser
            or self.role == self.Role.ADMIN
        )

    @property
    def is_customer(self):
        return self.role == self.Role.CUSTOMER

    @property
    def is_vendor(self):
        return self.role == self.Role.VENDOR

    @property
    def is_rider(self):
        return self.role == self.Role.RIDER

    def __str__(self):
        return f"{self.username} ({self.get_role_display()})"
