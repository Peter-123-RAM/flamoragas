
import base64
import json
import logging
import re
import time

from decimal import Decimal, InvalidOperation
from urllib.parse import urlparse

import requests

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from orders.models import Order
from orders.views import activate_paid_delivery

from vendors.models import Vendor

from .forms import PaymentMethodForm
from .models import Payment, VendorRegistrationPayment


logger = logging.getLogger(__name__)


# =========================================================
# CUSTOM MPESA EXCEPTION
# =========================================================

class MpesaPaymentUncertainError(Exception):
    """
    The STK request may have reached Safaricom.

    The payment must remain pending until its actual status
    is confirmed.
    """
    pass


# =========================================================
# PHONE NUMBER NORMALIZATION
# =========================================================

def normalize_phone(phone_number):
    if not phone_number:
        raise ValueError("Phone number is required.")

    phone = re.sub(r"\D", "", str(phone_number))

    if phone.startswith("0"):
        phone = "254" + phone[1:]

    elif phone.startswith("7") or phone.startswith("1"):
        phone = "254" + phone

    if not re.fullmatch(r"254[17]\d{8}", phone):
        raise ValueError("Invalid Kenyan phone number.")

    return phone


# =========================================================
# ORDER PAYMENT STATUS
# =========================================================

def refresh_order_payment_status(order):
    payments = order.payments.all()

    if payments.filter(
        status=Payment.Status.SUCCESS
    ).exists():

        new_status = Order.PaymentStatus.PAID

    elif payments.filter(
        status__in=[
            Payment.Status.INITIATED,
            Payment.Status.PENDING,
        ]
    ).exists():

        new_status = Order.PaymentStatus.PENDING

    else:
        new_status = Order.PaymentStatus.UNPAID

    if order.payment_status != new_status:

        order.payment_status = new_status

        order.save(
            update_fields=[
                "payment_status",
                "updated_at",
            ]
        )

    return new_status


# =========================================================
# MPESA CONFIGURATION
# =========================================================

def get_mpesa_base_url():

    environment = str(
        getattr(
            settings,
            "MPESA_ENVIRONMENT",
            "sandbox",
        )
    ).strip().lower()

    if environment == "production":
        return "https://api.safaricom.co.ke"

    if environment == "sandbox":
        return "https://sandbox.safaricom.co.ke"

    raise ValueError(
        "MPESA_ENVIRONMENT must be sandbox or production."
    )


def get_mpesa_timeout():

    connect_timeout = getattr(
        settings,
        "MPESA_CONNECT_TIMEOUT",
        10,
    )

    read_timeout = getattr(
        settings,
        "MPESA_READ_TIMEOUT",
        30,
    )

    try:
        connect_timeout = int(connect_timeout)
        read_timeout = int(read_timeout)

    except (TypeError, ValueError) as error:

        raise ValueError(
            "Invalid M-Pesa timeout configuration."
        ) from error

    if connect_timeout <= 0 or read_timeout <= 0:

        raise ValueError(
            "M-Pesa timeouts must be greater than zero."
        )

    return connect_timeout, read_timeout


# =========================================================
# MPESA ACCESS TOKEN
# =========================================================

def get_mpesa_access_token():

    consumer_key = str(
        getattr(
            settings,
            "MPESA_CONSUMER_KEY",
            "",
        )
    ).strip()

    consumer_secret = str(
        getattr(
            settings,
            "MPESA_CONSUMER_SECRET",
            "",
        )
    ).strip()

    if not consumer_key or not consumer_secret:

        raise ValueError(
            "M-Pesa credentials are missing."
        )

    url = (
        f"{get_mpesa_base_url()}"
        "/oauth/v1/generate"
    )

    last_error = None

    for attempt in range(1, 4):

        try:

            response = requests.get(
                url,
                params={
                    "grant_type": "client_credentials",
                },
                auth=(
                    consumer_key,
                    consumer_secret,
                ),
                headers={
                    "Accept": "application/json",
                },
                timeout=get_mpesa_timeout(),
            )

            if 400 <= response.status_code < 500:

                raise ValueError(
                    "Daraja rejected OAuth authentication. "
                    "Check your credentials and environment."
                )

            response.raise_for_status()

            result = response.json()

            access_token = result.get("access_token")

            if not access_token:

                raise ValueError(
                    "Daraja did not return an access token."
                )

            return access_token

        except ValueError:
            raise

        except requests.exceptions.RequestException as error:

            last_error = error

            logger.warning(
                "Daraja OAuth attempt %s failed: %s",
                attempt,
                type(error).__name__,
            )

            if attempt < 3:
                time.sleep(attempt * 2)

    raise ValueError(
        "Could not obtain a Daraja access token. "
        f"Error: "
        f"{type(last_error).__name__ if last_error else 'Unknown'}"
    )


# =========================================================
# GENERATE MPESA PASSWORD
# =========================================================

def generate_mpesa_password():

    shortcode = str(
        getattr(
            settings,
            "MPESA_SHORTCODE",
            "",
        )
    ).strip()

    passkey = str(
        getattr(
            settings,
            "MPESA_PASSKEY",
            "",
        )
    ).strip()

    if not shortcode or not passkey:

        raise ValueError(
            "M-Pesa shortcode or passkey is missing."
        )

    if not shortcode.isdigit():

        raise ValueError(
            "M-Pesa shortcode must contain digits only."
        )

    timestamp = timezone.localtime().strftime(
        "%Y%m%d%H%M%S"
    )

    raw_password = (
        f"{shortcode}{passkey}{timestamp}"
    )

    password = base64.b64encode(
        raw_password.encode("utf-8")
    ).decode("utf-8")

    return password, timestamp


# =========================================================
# SHARED STK PUSH REQUEST
# =========================================================

def send_mpesa_stk_push(
    phone_number,
    amount,
    account_reference,
    transaction_description,
):
    """
    Send an STK Push using the GASLINK business shortcode.

    Both customer payments and vendor registration payments
    use this shared Daraja integration.
    """

    shortcode = str(
        getattr(
            settings,
            "MPESA_SHORTCODE",
            "",
        )
    ).strip()

    callback_url = str(
        getattr(
            settings,
            "MPESA_CALLBACK_URL",
            "",
        )
    ).strip()

    transaction_type = str(
        getattr(
            settings,
            "MPESA_TRANSACTION_TYPE",
            "CustomerPayBillOnline",
        )
    ).strip()

    if not shortcode or not shortcode.isdigit():

        raise ValueError(
            "Invalid or missing M-Pesa shortcode."
        )

    parsed_callback = urlparse(callback_url)

    if (
        parsed_callback.scheme != "https"
        or not parsed_callback.netloc
    ):

        raise ValueError(
            "M-Pesa callback must be a valid HTTPS URL."
        )

    if transaction_type not in (
        "CustomerPayBillOnline",
        "CustomerBuyGoodsOnline",
    ):

        raise ValueError(
            "Invalid M-Pesa transaction type."
        )

    phone_number = normalize_phone(phone_number)

    try:

        amount_decimal = Decimal(str(amount))

    except (
        InvalidOperation,
        TypeError,
        ValueError,
    ) as error:

        raise ValueError(
            "Invalid payment amount."
        ) from error

    if (
        not amount_decimal.is_finite()
        or amount_decimal <= 0
    ):

        raise ValueError(
            "Payment amount must be greater than zero."
        )

    if amount_decimal != amount_decimal.to_integral_value():

        raise ValueError(
            "M-Pesa payments must use whole Kenyan shillings."
        )

    amount = int(amount_decimal)

    token = get_mpesa_access_token()

    password, timestamp = generate_mpesa_password()

    payload = {
        "BusinessShortCode": shortcode,
        "Password": password,
        "Timestamp": timestamp,
        "TransactionType": transaction_type,
        "Amount": amount,
        "PartyA": phone_number,
        "PartyB": shortcode,
        "PhoneNumber": phone_number,
        "CallBackURL": callback_url,
        "AccountReference": str(account_reference)[:12],
        "TransactionDesc": str(transaction_description)[:13],
    }

    url = (
        f"{get_mpesa_base_url()}"
        "/mpesa/stkpush/v1/processrequest"
    )

    try:

        response = requests.post(
            url,
            json=payload,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "GASLINK-KISII/1.0",
            },
            timeout=get_mpesa_timeout(),
        )

    except requests.exceptions.ConnectTimeout as error:

        raise ValueError(
            "Could not establish a connection to Safaricom. "
            "Please try again later."
        ) from error

    except requests.exceptions.RequestException as error:

        raise MpesaPaymentUncertainError(
            "The payment request encountered a network error. "
            "It may have reached Safaricom. "
            "Check its status before retrying."
        ) from error

    try:

        result = response.json()

    except ValueError as error:

        if response.status_code >= 500:

            raise MpesaPaymentUncertainError(
                "Safaricom returned a server error."
            ) from error

        raise ValueError(
            "Safaricom returned an invalid STK response."
        ) from error

    if not isinstance(result, dict):

        raise MpesaPaymentUncertainError(
            "Safaricom returned an unexpected response."
        )

    if not response.ok:

        if response.status_code >= 500:

            raise MpesaPaymentUncertainError(
                "Safaricom encountered a server error."
            )

        raise ValueError(
            "M-Pesa rejected the request. "
            f"Code: {result.get('errorCode', 'Unknown')}. "
            f"Description: "
            f"{result.get('errorMessage', 'Request rejected.')}"
        )

    if str(result.get("ResponseCode", "")) != "0":

        raise ValueError(
            result.get(
                "ResponseDescription",
                "Safaricom did not accept the STK request.",
            )
        )

    checkout_request_id = result.get(
        "CheckoutRequestID"
    )

    merchant_request_id = result.get(
        "MerchantRequestID"
    )

    if not checkout_request_id or not merchant_request_id:

        raise MpesaPaymentUncertainError(
            "Safaricom returned an incomplete STK response."
        )

    return {
        "response": result,
        "phone_number": phone_number,
        "checkout_request_id": checkout_request_id,
        "merchant_request_id": merchant_request_id,
    }


# =========================================================
# INITIATE CUSTOMER ORDER PAYMENT
# =========================================================

def initiate_mpesa_payment(payment):

    stk_result = send_mpesa_stk_push(
        phone_number=payment.phone_number,
        amount=payment.amount,
        account_reference=f"GAS-{str(payment.order_id)[:8]}",
        transaction_description="GASLINK ORDER",
    )

    payment.phone_number = stk_result["phone_number"]

    payment.merchant_request_id = (
        stk_result["merchant_request_id"]
    )

    payment.checkout_request_id = (
        stk_result["checkout_request_id"]
    )

    payment.status = Payment.Status.PENDING

    payment.result_code = ""

    payment.result_description = (
        "STK Push accepted. Awaiting customer confirmation."
    )

    payment.save(
        update_fields=[
            "phone_number",
            "merchant_request_id",
            "checkout_request_id",
            "status",
            "result_code",
            "result_description",
            "updated_at",
        ]
    )

    order = payment.order

    order.payment_status = Order.PaymentStatus.PENDING

    order.save(
        update_fields=[
            "payment_status",
            "updated_at",
        ]
    )

    logger.info(
        "Customer STK Push accepted: payment_id=%s checkout_request_id=%s",
        payment.pk,
        payment.checkout_request_id,
    )

    return stk_result["response"]


# =========================================================
# INITIATE VENDOR REGISTRATION PAYMENT
# =========================================================

def initiate_vendor_registration_payment(payment):
    """
    Initiate the vendor registration STK Push.

    The amount comes from the VendorRegistrationPayment
    database record, which is populated from the configurable
    VendorRegistrationSettings model.

    No hardcoded registration fee is used here.
    """

    stk_result = send_mpesa_stk_push(
        phone_number=payment.phone_number,
        amount=payment.amount,
        account_reference=f"VREG-{payment.vendor_id}",
        transaction_description="GASLINK VENDOR REG",
    )

    payment.phone_number = stk_result["phone_number"]

    payment.checkout_request_id = (
        stk_result["checkout_request_id"]
    )

    payment.merchant_request_id = (
        stk_result["merchant_request_id"]
    )

    payment.status = VendorRegistrationPayment.Status.PENDING

    payment.result_code = ""

    payment.result_description = (
        "Registration STK Push accepted. "
        "Awaiting payment confirmation."
    )

    payment.save(
        update_fields=[
            "phone_number",
            "checkout_request_id",
            "merchant_request_id",
            "status",
            "result_code",
            "result_description",
            "updated_at",
        ]
    )

    logger.info(
        "Vendor registration STK accepted: vendor_id=%s payment_id=%s",
        payment.vendor_id,
        payment.pk,
    )

    return stk_result["response"]


# =========================================================
# PAYMENT PAGE
# =========================================================

@login_required
def payment_page(request, order_id):

    order = get_object_or_404(
        Order,
        pk=order_id,
        customer=request.user,
    )

    if order.status == Order.Status.CANCELLED:

        messages.error(
            request,
            "Payment cannot be made for a cancelled order.",
        )

        return redirect("orders:order_list")

    if order.payment_status == Order.PaymentStatus.PAID:

        successful_payment = order.payments.filter(
            status=Payment.Status.SUCCESS
        ).order_by("-created_at").first()

        if successful_payment:

            return redirect(
                "payments:success",
                payment_reference=successful_payment.payment_reference,
            )

        messages.info(
            request,
            "This order has already been paid.",
        )

        return redirect("orders:order_list")

    existing_active_payment = order.payments.filter(
        status__in=[
            Payment.Status.INITIATED,
            Payment.Status.PENDING,
        ]
    ).order_by("-created_at").first()

    if existing_active_payment:

        return redirect(
            "payments:success",
            payment_reference=existing_active_payment.payment_reference,
        )

    form = PaymentMethodForm(request.POST or None)

    if request.method == "POST" and form.is_valid():

        method = form.cleaned_data["method"]

        phone_number = form.cleaned_data.get(
            "phone_number",
            "",
        )

        try:

            order_amount = Decimal(
                str(order.total_amount)
            )

        except (
            InvalidOperation,
            TypeError,
            ValueError,
        ):

            messages.error(
                request,
                "This order has an invalid payment amount.",
            )

            return redirect("orders:order_list")

        if (
            not order_amount.is_finite()
            or order_amount <= 0
        ):

            messages.error(
                request,
                "This order has an invalid payment amount.",
            )

            return redirect("orders:order_list")

        if (
            method == Payment.Method.MPESA
            and order_amount != order_amount.to_integral_value()
        ):

            messages.error(
                request,
                "M-Pesa requires a whole Kenyan shilling amount.",
            )

            return redirect("orders:order_list")

        if method == Payment.Method.MPESA:

            try:

                phone_number = normalize_phone(
                    phone_number
                )

            except ValueError as error:

                messages.error(request, str(error))

                return render(
                    request,
                    "payment_page.html",
                    {
                        "order": order,
                        "form": form,
                    },
                )

        with transaction.atomic():

            locked_order = Order.objects.select_for_update().get(
                pk=order.pk,
                customer=request.user,
            )

            if (
                locked_order.payment_status
                == Order.PaymentStatus.PAID
            ):

                messages.info(
                    request,
                    "This order has already been paid.",
                )

                return redirect("orders:order_list")

            existing_active_payment = locked_order.payments.filter(
                status__in=[
                    Payment.Status.INITIATED,
                    Payment.Status.PENDING,
                ]
            ).order_by("-created_at").first()

            if existing_active_payment:

                return redirect(
                    "payments:success",
                    payment_reference=existing_active_payment.payment_reference,
                )

            payment = Payment.objects.create(
                order=locked_order,
                method=method,
                amount=locked_order.total_amount,
                currency="KES",
                phone_number=(
                    phone_number
                    if method == Payment.Method.MPESA
                    else ""
                ),
                status=(
                    Payment.Status.PENDING
                    if method == Payment.Method.COD
                    else Payment.Status.INITIATED
                ),
            )

            locked_order.payment_status = (
                Order.PaymentStatus.PENDING
            )

            locked_order.save(
                update_fields=[
                    "payment_status",
                    "updated_at",
                ]
            )

        # -------------------------------------------------
        # CASH ON DELIVERY
        # -------------------------------------------------

        if method == Payment.Method.COD:

            messages.success(
                request,
                "Your order has been placed with Cash on Delivery.",
            )

            return redirect(
                "payments:success",
                payment_reference=payment.payment_reference,
            )

        # -------------------------------------------------
        # MPESA PAYMENT
        # -------------------------------------------------

        try:

            initiate_mpesa_payment(payment)

            messages.success(
                request,
                "M-Pesa payment request sent. "
                "Check your phone and enter your PIN.",
            )

            return redirect(
                "payments:success",
                payment_reference=payment.payment_reference,
            )

        except MpesaPaymentUncertainError as error:

            logger.warning(
                "Uncertain M-Pesa initiation: reference=%s",
                payment.payment_reference,
            )

            with transaction.atomic():

                locked_payment = Payment.objects.select_for_update().get(
                    pk=payment.pk
                )

                locked_order = Order.objects.select_for_update().get(
                    pk=payment.order_id
                )

                if locked_payment.status != Payment.Status.SUCCESS:

                    locked_payment.status = Payment.Status.PENDING

                    locked_payment.result_description = str(error)

                    locked_payment.save(
                        update_fields=[
                            "status",
                            "result_description",
                            "updated_at",
                        ]
                    )

                refresh_order_payment_status(locked_order)

            messages.warning(
                request,
                "Your M-Pesa request may have reached Safaricom. "
                "Do not pay again until this attempt is checked.",
            )

            return redirect(
                "payments:success",
                payment_reference=payment.payment_reference,
            )

        except ValueError as error:

            logger.warning(
                "M-Pesa initiation failed: reference=%s",
                payment.payment_reference,
            )

            with transaction.atomic():

                locked_payment = Payment.objects.select_for_update().get(
                    pk=payment.pk
                )

                locked_order = Order.objects.select_for_update().get(
                    pk=payment.order_id
                )

                if locked_payment.status != Payment.Status.SUCCESS:

                    locked_payment.status = Payment.Status.FAILED

                    locked_payment.result_description = str(error)

                    locked_payment.save(
                        update_fields=[
                            "status",
                            "result_description",
                            "updated_at",
                        ]
                    )

                refresh_order_payment_status(locked_order)

            payment.refresh_from_db()

            if payment.status == Payment.Status.SUCCESS:

                return redirect(
                    "payments:success",
                    payment_reference=payment.payment_reference,
                )

            messages.error(
                request,
                f"Could not initiate M-Pesa payment: {error}",
            )

            return redirect(
                "payments:failed",
                payment_reference=payment.payment_reference,
            )

        except Exception:

            logger.exception(
                "Unexpected M-Pesa initiation error: reference=%s",
                payment.payment_reference,
            )

            with transaction.atomic():

                locked_payment = Payment.objects.select_for_update().get(
                    pk=payment.pk
                )

                locked_order = Order.objects.select_for_update().get(
                    pk=payment.order_id
                )

                if locked_payment.status != Payment.Status.SUCCESS:

                    locked_payment.status = Payment.Status.PENDING

                    locked_payment.result_description = (
                        "An unexpected error occurred. "
                        "Manual payment verification is required."
                    )

                    locked_payment.save(
                        update_fields=[
                            "status",
                            "result_description",
                            "updated_at",
                        ]
                    )

                refresh_order_payment_status(locked_order)

            messages.warning(
                request,
                "We could not confirm the payment request. "
                "Please contact support before trying again.",
            )

            return redirect(
                "payments:success",
                payment_reference=payment.payment_reference,
            )

    return render(
        request,
        "payment_page.html",
        {
            "order": order,
            "form": form,
        },
    )


# =========================================================
# EXTRACT SAFARICOM CALLBACK METADATA
# =========================================================

def extract_mpesa_metadata(stk_callback):

    callback_metadata = (
        stk_callback.get("CallbackMetadata") or {}
    )

    if not isinstance(callback_metadata, dict):
        return {}

    items = callback_metadata.get("Item") or []

    if not isinstance(items, list):
        return {}

    metadata = {}

    for item in items:

        if not isinstance(item, dict):
            continue

        name = item.get("Name")

        if name and "Value" in item:
            metadata[name] = item["Value"]

    return metadata


# =========================================================
# VERIFY CALLBACK PAYMENT DETAILS
# =========================================================

def verify_callback_payment(
    payment,
    stk_callback,
    customer_payment=False,
):
    """
    Shared verification for customer and vendor payments.

    Checks:
    - MerchantRequestID
    - M-Pesa receipt
    - Amount
    - Phone number
    - Duplicate receipts across both payment models
    """

    metadata = extract_mpesa_metadata(stk_callback)

    receipt = metadata.get("MpesaReceiptNumber")

    callback_amount = metadata.get("Amount")

    callback_phone = metadata.get("PhoneNumber")

    callback_merchant_id = stk_callback.get(
        "MerchantRequestID"
    )

    # -----------------------------------------------------
    # MERCHANT REQUEST ID
    # -----------------------------------------------------

    valid_merchant = (
        bool(callback_merchant_id)
        and str(callback_merchant_id).strip()
        == str(payment.merchant_request_id).strip()
    )

    # -----------------------------------------------------
    # RECEIPT
    # -----------------------------------------------------

    valid_receipt = bool(
        receipt and str(receipt).strip()
    )

    # -----------------------------------------------------
    # AMOUNT
    # -----------------------------------------------------

    try:

        received_amount = Decimal(
            str(callback_amount)
        )

        expected_amount = Decimal(
            str(payment.amount)
        )

        valid_amount = (
            received_amount.is_finite()
            and expected_amount.is_finite()
            and received_amount == expected_amount
        )

    except (
        InvalidOperation,
        TypeError,
        ValueError,
    ):

        valid_amount = False

    # -----------------------------------------------------
    # PHONE NUMBER
    # -----------------------------------------------------

    try:

        valid_phone = (
            normalize_phone(callback_phone)
            == normalize_phone(payment.phone_number)
        )

    except (ValueError, TypeError):

        valid_phone = False

    # -----------------------------------------------------
    # DUPLICATE RECEIPT CHECK
    # -----------------------------------------------------

    if not valid_receipt:

        duplicate_receipt = False

    elif customer_payment:

        duplicate_customer_receipt = Payment.objects.filter(
            mpesa_receipt_number=str(receipt).strip()
        ).exclude(
            pk=payment.pk
        ).exists()

        duplicate_vendor_receipt = (
            VendorRegistrationPayment.objects.filter(
                mpesa_receipt_number=str(receipt).strip()
            ).exists()
        )

        duplicate_receipt = (
            duplicate_customer_receipt
            or duplicate_vendor_receipt
        )

    else:

        duplicate_customer_receipt = Payment.objects.filter(
            mpesa_receipt_number=str(receipt).strip()
        ).exists()

        duplicate_vendor_receipt = (
            VendorRegistrationPayment.objects.filter(
                mpesa_receipt_number=str(receipt).strip()
            ).exclude(
                pk=payment.pk
            ).exists()
        )

        duplicate_receipt = (
            duplicate_customer_receipt
            or duplicate_vendor_receipt
        )

    valid = (
        valid_merchant
        and valid_receipt
        and valid_amount
        and valid_phone
        and not duplicate_receipt
    )

    return {
        "valid": valid,
        "receipt": (
            str(receipt).strip()
            if valid_receipt
            else None
        ),
        "valid_merchant": valid_merchant,
        "valid_receipt": valid_receipt,
        "valid_amount": valid_amount,
        "valid_phone": valid_phone,
        "duplicate_receipt": duplicate_receipt,
    }


# =========================================================
# PROCESS VENDOR REGISTRATION CALLBACK
# =========================================================

def _process_vendor_registration_callback(
    payment_id,
    result_code,
    result_description,
    callback,
    stk_callback,
):
    """
    Process one vendor registration payment.

    The vendor is activated only after every payment
    verification check succeeds.
    """

    vendor_id = VendorRegistrationPayment.objects.filter(
        pk=payment_id
    ).values_list(
        "vendor_id",
        flat=True,
    ).get()

    with transaction.atomic():

        vendor = Vendor.objects.select_for_update().select_related(
            "owner"
        ).get(pk=vendor_id)

        payment = VendorRegistrationPayment.objects.select_for_update().get(
            pk=payment_id
        )

        if payment.status == VendorRegistrationPayment.Status.SUCCESS:

            return JsonResponse(
                {
                    "ResultCode": 0,
                    "ResultDesc": "Already processed",
                },
                status=200,
            )

        payment.callback_data = callback

        payment.result_code = str(result_code)

        payment.result_description = result_description

        # -------------------------------------------------
        # PAYMENT FAILED OR CANCELLED
        # -------------------------------------------------

        if str(result_code).strip() != "0":

            payment.status = VendorRegistrationPayment.Status.FAILED

            payment.save(
                update_fields=[
                    "callback_data",
                    "result_code",
                    "result_description",
                    "status",
                    "updated_at",
                ]
            )

            logger.warning(
                "Vendor registration payment failed: vendor_id=%s result_code=%s",
                vendor.pk,
                result_code,
            )

            return JsonResponse(
                {
                    "ResultCode": 0,
                    "ResultDesc": "Payment failure recorded",
                },
                status=200,
            )

        # -------------------------------------------------
        # VERIFY SUCCESSFUL PAYMENT
        # -------------------------------------------------

        verification = verify_callback_payment(
            payment=payment,
            stk_callback=stk_callback,
            customer_payment=False,
        )

        if not verification["valid"]:

            payment.status = VendorRegistrationPayment.Status.PENDING

            payment.result_description = (
                "Safaricom reported success, but one or more "
                "payment verification checks failed. "
                "Manual verification is required."
            )

            payment.save(
                update_fields=[
                    "callback_data",
                    "result_code",
                    "result_description",
                    "status",
                    "updated_at",
                ]
            )

            logger.critical(
                "Vendor payment verification failed: vendor_id=%s "
                "merchant=%s receipt=%s amount=%s phone=%s duplicate=%s",
                vendor.pk,
                verification["valid_merchant"],
                verification["valid_receipt"],
                verification["valid_amount"],
                verification["valid_phone"],
                verification["duplicate_receipt"],
            )

            return JsonResponse(
                {
                    "ResultCode": 0,
                    "ResultDesc": "Accepted for verification",
                },
                status=200,
            )

        # -------------------------------------------------
        # MARK PAYMENT SUCCESSFUL
        # -------------------------------------------------

        payment.status = VendorRegistrationPayment.Status.SUCCESS

        payment.mpesa_receipt_number = verification["receipt"]

        payment.paid_at = payment.paid_at or timezone.now()

        payment.result_description = (
            "Vendor registration payment completed successfully."
        )

        payment.save(
            update_fields=[
                "callback_data",
                "result_code",
                "result_description",
                "status",
                "mpesa_receipt_number",
                "paid_at",
                "updated_at",
            ]
        )

        # -------------------------------------------------
        # APPROVE VENDOR
        # -------------------------------------------------

        vendor.status = Vendor.Status.APPROVED

        vendor.approved_at = timezone.now()

        vendor.rejection_reason = ""

        vendor.save(
            update_fields=[
                "status",
                "approved_at",
                "rejection_reason",
                "updated_at",
            ]
        )

        # -------------------------------------------------
        # ACTIVATE VENDOR ACCOUNT
        # -------------------------------------------------

        owner = vendor.owner

        owner.role = "VENDOR"

        owner.is_active = True

        owner.save(
            update_fields=[
                "role",
                "is_active",
            ]
        )

        logger.info(
            "VENDOR REGISTRATION SUCCESSFUL: vendor_id=%s receipt=%s",
            vendor.pk,
            verification["receipt"],
        )

    return JsonResponse(
        {
            "ResultCode": 0,
            "ResultDesc": "Vendor registration confirmed",
        },
        status=200,
    )


# =========================================================
# PROCESS CUSTOMER ORDER PAYMENT CALLBACK
# =========================================================

def _process_customer_payment_callback(
    payment_id,
    result_code,
    result_description,
    callback,
    stk_callback,
):
    """
    Process a customer order payment.

    Preserves the existing customer order payment process
    and rider delivery activation.
    """

    order_id = Payment.objects.filter(
        pk=payment_id
    ).values_list(
        "order_id",
        flat=True,
    ).get()

    with transaction.atomic():

        order = Order.objects.select_for_update().get(
            pk=order_id
        )

        payment = Payment.objects.select_for_update().get(
            pk=payment_id
        )

        if payment.status == Payment.Status.SUCCESS:

            return JsonResponse(
                {
                    "ResultCode": 0,
                    "ResultDesc": "Already processed",
                },
                status=200,
            )

        payment.callback_data = callback

        payment.result_code = str(result_code)

        payment.result_description = result_description

        # -------------------------------------------------
        # CUSTOMER PAYMENT FAILED OR CANCELLED
        # -------------------------------------------------

        if str(result_code).strip() != "0":

            payment.status = Payment.Status.FAILED

            payment.save(
                update_fields=[
                    "callback_data",
                    "result_code",
                    "result_description",
                    "status",
                    "updated_at",
                ]
            )

            refresh_order_payment_status(order)

            logger.warning(
                "Customer payment failed: reference=%s result_code=%s",
                payment.payment_reference,
                result_code,
            )

            return JsonResponse(
                {
                    "ResultCode": 0,
                    "ResultDesc": "Payment failure recorded",
                },
                status=200,
            )

        # -------------------------------------------------
        # VERIFY SUCCESSFUL CUSTOMER PAYMENT
        # -------------------------------------------------

        verification = verify_callback_payment(
            payment=payment,
            stk_callback=stk_callback,
            customer_payment=True,
        )

        if not verification["valid"]:

            payment.status = Payment.Status.PENDING

            payment.result_description = (
                "Payment verification was unsuccessful. "
                "Manual verification is required."
            )

            payment.save(
                update_fields=[
                    "callback_data",
                    "result_code",
                    "result_description",
                    "status",
                    "updated_at",
                ]
            )

            logger.critical(
                "Customer payment verification failed: reference=%s "
                "merchant=%s receipt=%s amount=%s phone=%s duplicate=%s",
                payment.payment_reference,
                verification["valid_merchant"],
                verification["valid_receipt"],
                verification["valid_amount"],
                verification["valid_phone"],
                verification["duplicate_receipt"],
            )

            return JsonResponse(
                {
                    "ResultCode": 0,
                    "ResultDesc": "Accepted for verification",
                },
                status=200,
            )

        # -------------------------------------------------
        # PREVENT MULTIPLE SUCCESSFUL PAYMENTS PER ORDER
        # -------------------------------------------------

        another_successful_payment = Payment.objects.filter(
            order=order,
            status=Payment.Status.SUCCESS,
        ).exclude(
            pk=payment.pk
        ).exists()

        if another_successful_payment:

            payment.status = Payment.Status.PENDING

            payment.result_description = (
                "Another payment for this order is already successful. "
                "Manual verification is required."
            )

            payment.save(
                update_fields=[
                    "callback_data",
                    "result_code",
                    "result_description",
                    "status",
                    "updated_at",
                ]
            )

            logger.critical(
                "Possible duplicate order payment: reference=%s",
                payment.payment_reference,
            )

            return JsonResponse(
                {
                    "ResultCode": 0,
                    "ResultDesc": "Accepted for verification",
                },
                status=200,
            )

        # -------------------------------------------------
        # MARK CUSTOMER PAYMENT SUCCESSFUL
        # -------------------------------------------------

        payment.status = Payment.Status.SUCCESS

        payment.mpesa_receipt_number = verification["receipt"]

        payment.paid_at = payment.paid_at or timezone.now()

        payment.result_description = (
            "M-Pesa payment completed successfully."
        )

        payment.save(
            update_fields=[
                "callback_data",
                "result_code",
                "result_description",
                "status",
                "mpesa_receipt_number",
                "paid_at",
                "updated_at",
            ]
        )

        # -------------------------------------------------
        # MARK ORDER AS PAID
        # -------------------------------------------------

        order.payment_status = Order.PaymentStatus.PAID

        order.save(
            update_fields=[
                "payment_status",
                "updated_at",
            ]
        )

        # -------------------------------------------------
        # ACTIVATE THE SELECTED DELIVERY
        # -------------------------------------------------

        activation_succeeded = activate_paid_delivery(order)

        if not activation_succeeded:

            logger.warning(
                "Payment succeeded but rider activation did not complete: "
                "order_id=%s payment_reference=%s",
                order.pk,
                payment.payment_reference,
            )

        logger.info(
            "CUSTOMER PAYMENT SUCCESSFUL: reference=%s receipt=%s order_id=%s",
            payment.payment_reference,
            verification["receipt"],
            order.pk,
        )

    return JsonResponse(
        {
            "ResultCode": 0,
            "ResultDesc": "Customer payment confirmed",
        },
        status=200,
    )


# =========================================================
# MPESA CALLBACK
# =========================================================

@csrf_exempt
@require_POST
def mpesa_callback(request):
    """
    Main Safaricom callback endpoint.

    Handles both:

    1. Customer order payments.
    2. Vendor registration payments.

    The payment type is identified using the unique
    CheckoutRequestID.
    """

    checkout_request_id = None

    try:

        # -------------------------------------------------
        # VALIDATE REQUEST BODY
        # -------------------------------------------------

        if not request.body:

            logger.error(
                "M-Pesa callback received an empty body."
            )

            return JsonResponse(
                {
                    "ResultCode": 1,
                    "ResultDesc": "Empty callback body",
                },
                status=400,
            )

        try:

            callback = json.loads(
                request.body.decode("utf-8")
            )

        except (
            json.JSONDecodeError,
            UnicodeDecodeError,
        ):

            logger.exception(
                "M-Pesa callback contained invalid JSON."
            )

            return JsonResponse(
                {
                    "ResultCode": 1,
                    "ResultDesc": "Invalid JSON",
                },
                status=400,
            )

        if not isinstance(callback, dict):

            return JsonResponse(
                {
                    "ResultCode": 1,
                    "ResultDesc": "Invalid callback structure",
                },
                status=400,
            )

        body = callback.get("Body")

        if not isinstance(body, dict):

            return JsonResponse(
                {
                    "ResultCode": 1,
                    "ResultDesc": "Missing callback Body",
                },
                status=400,
            )

        stk_callback = body.get("stkCallback")

        if not isinstance(stk_callback, dict):

            return JsonResponse(
                {
                    "ResultCode": 1,
                    "ResultDesc": "Missing STK callback",
                },
                status=400,
            )

        checkout_request_id = stk_callback.get(
            "CheckoutRequestID"
        )

        result_code = stk_callback.get(
            "ResultCode"
        )

        result_description = str(
            stk_callback.get(
                "ResultDesc",
                "",
            )
        )

        if (
            not checkout_request_id
            or result_code is None
        ):

            return JsonResponse(
                {
                    "ResultCode": 1,
                    "ResultDesc": "Missing callback information",
                },
                status=400,
            )

        logger.info(
            "Safaricom callback received: checkout_request_id=%s result_code=%s",
            checkout_request_id,
            result_code,
        )

        # -------------------------------------------------
        # IDENTIFY CUSTOMER OR VENDOR PAYMENT
        # -------------------------------------------------

        customer_payment_id = Payment.objects.filter(
            checkout_request_id=checkout_request_id
        ).values_list(
            "pk",
            flat=True,
        ).first()

        vendor_payment_id = VendorRegistrationPayment.objects.filter(
            checkout_request_id=checkout_request_id
        ).values_list(
            "pk",
            flat=True,
        ).first()

        # A checkout ID must not belong to two payments.

        if customer_payment_id and vendor_payment_id:

            logger.critical(
                "CheckoutRequestID conflict: %s",
                checkout_request_id,
            )

            return JsonResponse(
                {
                    "ResultCode": 1,
                    "ResultDesc": "Payment reference conflict",
                },
                status=500,
            )

        # -------------------------------------------------
        # PROCESS VENDOR REGISTRATION PAYMENT
        # -------------------------------------------------

        if vendor_payment_id:

            return _process_vendor_registration_callback(
                payment_id=vendor_payment_id,
                result_code=result_code,
                result_description=result_description,
                callback=callback,
                stk_callback=stk_callback,
            )

        # -------------------------------------------------
        # PROCESS CUSTOMER ORDER PAYMENT
        # -------------------------------------------------

        if customer_payment_id:

            return _process_customer_payment_callback(
                payment_id=customer_payment_id,
                result_code=result_code,
                result_description=result_description,
                callback=callback,
                stk_callback=stk_callback,
            )

        # -------------------------------------------------
        # UNKNOWN CALLBACK
        # -------------------------------------------------

        logger.warning(
            "No payment found for CheckoutRequestID: %s",
            checkout_request_id,
        )

        return JsonResponse(
            {
                "ResultCode": 0,
                "ResultDesc": "Callback received",
            },
            status=200,
        )

    except Exception:

        logger.exception(
            "Critical error processing Safaricom callback: "
            "CheckoutRequestID=%s",
            checkout_request_id,
        )

        return JsonResponse(
            {
                "ResultCode": 1,
                "ResultDesc": "Callback processing failed",
            },
            status=500,
        )


# =========================================================
# PAYMENT SUCCESS / PENDING PAGE
# =========================================================

@login_required
def payment_success(request, payment_reference):

    payment = get_object_or_404(
        Payment.objects.select_related("order"),
        payment_reference=payment_reference,
        order__customer=request.user,
    )

    return render(
        request,
        "payment_success.html",
        {
            "payment": payment,
            "order": payment.order,

            # Human-readable references for display.
            "payment_display_reference": (
                payment.display_payment_reference
            ),

            "order_display_reference": (
                payment.order.display_order_number
            ),
        },
    )

# =========================================================
# PAYMENT STATUS API
# =========================================================

@login_required
@require_GET
def payment_status_api(request, payment_reference):

    payment = get_object_or_404(
        Payment.objects.select_related("order"),
        payment_reference=payment_reference,
        order__customer=request.user,
    )

    paid_at = None

    if payment.paid_at:
        paid_at = timezone.localtime(
            payment.paid_at
        ).strftime(
            "%d %b %Y, %H:%M"
        )

    is_successful = (
        payment.status == Payment.Status.SUCCESS
    )

    is_failed = payment.status in [
        Payment.Status.FAILED,
        Payment.Status.CANCELLED,
        Payment.Status.REVERSED,
    ]

    is_pending = payment.status in [
        Payment.Status.INITIATED,
        Payment.Status.PENDING,
    ]

    if is_successful:
        message = "Payment successful."

    elif payment.status == Payment.Status.CANCELLED:
        message = "Payment was cancelled."

    elif payment.status == Payment.Status.REVERSED:
        message = "Payment was reversed."

    elif payment.status == Payment.Status.FAILED:
        message = (
            "Payment failed. Please check the payment details."
        )

    else:
        message = (
            "Waiting for Safaricom payment confirmation."
        )

    return JsonResponse(
        {
            "success": is_successful,
            "failed": is_failed,
            "pending": is_pending,

            "status": payment.status,

            # Customer-facing references.
            "payment_reference": payment.display_payment_reference,
            "order_reference": payment.order.display_order_number,

            # Payment details.
            "amount": str(payment.amount),
            "currency": payment.currency,
            "method": payment.method,

            "order_payment_status": payment.order.payment_status,

            "receipt": payment.mpesa_receipt_number or "",
            "paid_at": paid_at,

            "result_description": (
                payment.result_description or ""
            ),

            "message": message,
        }
    )



# =========================================================
# PAYMENT FAILED PAGE
# =========================================================
@login_required
def payment_failed(request, payment_reference):

    payment = get_object_or_404(
        Payment.objects.select_related("order"),
        payment_reference=payment_reference,
        order__customer=request.user,
    )

    return render(
        request,
        "payment_failed.html",
        {
            "payment": payment,
            "order": payment.order,

            # Human-readable references for display.
            "payment_display_reference": (
                payment.display_payment_reference
            ),

            "order_display_reference": (
                payment.order.display_order_number
            ),
        },
    )


# =========================================================
# CUSTOMER PAYMENT HISTORY
# =========================================================

@login_required
def payment_history(request):

    payments = Payment.objects.filter(
        order__customer=request.user
    ).select_related(
        "order",
    ).order_by(
        "-created_at"
    )

    context = {
        "payments": payments,

        "total_payments": payments.count(),

        "successful_payments": payments.filter(
            status=Payment.Status.SUCCESS
        ).count(),

        "pending_payments": payments.filter(
            status__in=[
                Payment.Status.INITIATED,
                Payment.Status.PENDING,
            ]
        ).count(),

        "failed_payments": payments.filter(
            status__in=[
                Payment.Status.FAILED,
                Payment.Status.CANCELLED,
                Payment.Status.REVERSED,
            ]
        ).count(),
    }

    return render(
        request,
        "payment_history.html",
        context,
    )
