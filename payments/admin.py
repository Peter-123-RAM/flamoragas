
from django.contrib import admin

from .models import (
    Payment,
    VendorRegistrationPayment,
    VendorRegistrationSettings,
)


# =========================================================
# CUSTOMER ORDER PAYMENTS
# =========================================================

@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):

    list_display = (
        'payment_reference',
        'order',
        'method',
        'amount',
        'phone_number',
        'status',
        'mpesa_receipt_number',
        'created_at',
        'paid_at',
    )

    list_filter = (
        'method',
        'status',
        'created_at',
    )

    search_fields = (
        'payment_reference',
        'order__order_number',
        'phone_number',
        'mpesa_receipt_number',
        'checkout_request_id',
        'merchant_request_id',
    )

    readonly_fields = (
        'payment_reference',
        'merchant_request_id',
        'checkout_request_id',
        'mpesa_receipt_number',
        'result_code',
        'result_description',
        'callback_data',
        'paid_at',
        'created_at',
        'updated_at',
    )

    ordering = ('-created_at',)

    list_per_page = 25


# =========================================================
# VENDOR REGISTRATION PAYMENTS
# =========================================================

@admin.register(VendorRegistrationPayment)
class VendorRegistrationPaymentAdmin(admin.ModelAdmin):

    list_display = (
        'payment_reference',
        'vendor',
        'amount',
        'currency',
        'phone_number',
        'status',
        'mpesa_receipt_number',
        'created_at',
        'paid_at',
    )

    list_filter = (
        'status',
        'currency',
        'created_at',
    )

    search_fields = (
        'payment_reference',
        'vendor__business_name',
        'vendor__owner__email',
        'phone_number',
        'mpesa_receipt_number',
        'checkout_request_id',
        'merchant_request_id',
    )

    readonly_fields = (
        'payment_reference',
        'vendor',
        'amount',
        'currency',
        'phone_number',
        'merchant_request_id',
        'checkout_request_id',
        'mpesa_receipt_number',
        'status',
        'result_code',
        'result_description',
        'callback_data',
        'paid_at',
        'created_at',
        'updated_at',
    )

    ordering = ('-created_at',)

    list_per_page = 25

    def has_add_permission(self, request):
        # Registration payments should be created by the application.
        return False

    def has_delete_permission(self, request, obj=None):
        # Preserve transaction records.
        return False


# =========================================================
# VENDOR REGISTRATION FEE SETTINGS
# =========================================================

@admin.register(VendorRegistrationSettings)
class VendorRegistrationSettingsAdmin(admin.ModelAdmin):

    list_display = (
        'registration_fee',
        'updated_at',
    )

    fields = (
        'registration_fee',
        'updated_at',
    )

    readonly_fields = (
        'updated_at',
    )

    def has_add_permission(self, request):
        # Only one global settings record is allowed.
        if VendorRegistrationSettings.objects.exists():
            return False

        return super().has_add_permission(request)

    def has_delete_permission(self, request, obj=None):
        # Prevent accidental deletion of the registration fee settings.
        return False
