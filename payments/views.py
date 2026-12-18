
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
from django.core.exceptions import ValidationError
from django.db import transaction, IntegrityError
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST, require_GET

from orders.models import Order
from deliveries.models import Delivery
from .forms import PaymentMethodForm
from .models import Payment


logger = logging.getLogger(__name__)


# =========================================================
# CUSTOM MPESA EXCEPTION
# =========================================================

class MpesaPaymentUncertainError(Exception):
    """The STK request may have reached Safaricom."""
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

    if payments.filter(status=Payment.Status.SUCCESS).exists():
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
        order.save(update_fields=["payment_status", "updated_at"])

    return new_status


# =========================================================
# ACTIVATE SELECTED RIDER AFTER SUCCESSFUL PAYMENT
# =========================================================

def activate_paid_delivery(order):
    """
    Assign the rider selected during checkout after payment
    has been successfully verified.

    The rider must already be stored on the Delivery record.
    This function does not select or invent a rider.
    """

    delivery = Delivery.objects.select_for_update().select_related(
        "rider"
    ).filter(
        order=order
    ).first()

    if not delivery:
        logger.error(
            "Paid order has no delivery record: order_id=%s",
            order.pk,
        )
        return False

    # Vendor deliveries do not require a GASLINK rider.
    if delivery.delivery_method != Order.DeliveryMethod.RIDER:
        logger.info(
            "Rider assignment skipped for vendor delivery: order_id=%s",
            order.pk,
        )
        return False

    # The rider should have been selected during checkout.
    if not delivery.rider_id:
        logger.error(
            "Paid rider delivery has no selected rider: order_id=%s",
            order.pk,
        )
        return False

    # Make this operation safe if it is called again.
    if delivery.status == Delivery.Status.ASSIGNED:
        logger.info(
            "Delivery already assigned: delivery_id=%s rider_id=%s",
            delivery.pk,
            delivery.rider_id,
        )
        return True

    if delivery.status != Delivery.Status.PENDING:
        logger.warning(
            "Delivery is not pending after payment: "
            "delivery_id=%s status=%s",
            delivery.pk,
            delivery.status,
        )
        return False

    try:
        selected_rider = delivery.rider

        delivery.assign_rider(selected_rider)

        logger.info(
            "RIDER ASSIGNED AFTER VERIFIED PAYMENT: "
            "order_id=%s delivery_id=%s rider_id=%s",
            order.pk,
            delivery.pk,
            selected_rider.pk,
        )

        return True

    except ValidationError:
        logger.exception(
            "Could not assign selected rider after payment: "
            "order_id=%s delivery_id=%s rider_id=%s",
            order.pk,
            delivery.pk,
            delivery.rider_id,
        )

        # Payment remains successful. The delivery needs attention.
        return False


# =========================================================
# MPESA CONFIGURATION
# =========================================================

def get_mpesa_base_url():
    environment = str(
        getattr(settings, "MPESA_ENVIRONMENT", "sandbox")
    ).strip().lower()

    if environment == "production":
        return "https://api.safaricom.co.ke"

    if environment == "sandbox":
        return "https://sandbox.safaricom.co.ke"

    raise ValueError("MPESA_ENVIRONMENT must be sandbox or production.")


def get_mpesa_timeout():
    connect_timeout = getattr(settings, "MPESA_CONNECT_TIMEOUT", 10)
    read_timeout = getattr(settings, "MPESA_READ_TIMEOUT", 30)

    try:
        connect_timeout = int(connect_timeout)
        read_timeout = int(read_timeout)
    except (TypeError, ValueError) as error:
        raise ValueError("Invalid M-Pesa timeout configuration.") from error

    if connect_timeout <= 0 or read_timeout <= 0:
        raise ValueError("M-Pesa timeouts must be greater than zero.")

    return connect_timeout, read_timeout


# =========================================================
# MPESA ACCESS TOKEN
# =========================================================

def get_mpesa_access_token():
    consumer_key = str(
        getattr(settings, "MPESA_CONSUMER_KEY", "")
    ).strip()

    consumer_secret = str(
        getattr(settings, "MPESA_CONSUMER_SECRET", "")
    ).strip()

    if not consumer_key or not consumer_secret:
        raise ValueError("M-Pesa credentials are missing.")

    url = f"{get_mpesa_base_url()}/oauth/v1/generate"

    last_error = None

    for attempt in range(1, 4):
        try:
            response = requests.get(
                url,
                params={"grant_type": "client_credentials"},
                auth=(consumer_key, consumer_secret),
                headers={"Accept": "application/json"},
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
                raise ValueError("Daraja did not return an access token.")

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
        f"Error: {type(last_error).__name__ if last_error else 'Unknown'}"
    )


# =========================================================
# GENERATE MPESA PASSWORD
# =========================================================

def generate_mpesa_password():
    shortcode = str(
        getattr(settings, "MPESA_SHORTCODE", "")
    ).strip()

    passkey = str(
        getattr(settings, "MPESA_PASSKEY", "")
    ).strip()

    if not shortcode or not passkey:
        raise ValueError("M-Pesa shortcode or passkey is missing.")

    if not shortcode.isdigit():
        raise ValueError("M-Pesa shortcode must contain digits only.")

    timestamp = timezone.localtime().strftime("%Y%m%d%H%M%S")

    raw_password = f"{shortcode}{passkey}{timestamp}"

    password = base64.b64encode(
        raw_password.encode("utf-8")
    ).decode("utf-8")

    return password, timestamp


# =========================================================
# INITIATE MPESA STK PUSH
# =========================================================

def initiate_mpesa_payment(payment):
    shortcode = str(
        getattr(settings, "MPESA_SHORTCODE", "")
    ).strip()

    callback_url = str(
        getattr(settings, "MPESA_CALLBACK_URL", "")
    ).strip()

    transaction_type = str(
        getattr(
            settings,
            "MPESA_TRANSACTION_TYPE",
            "CustomerPayBillOnline",
        )
    ).strip()

    if not shortcode or not shortcode.isdigit():
        raise ValueError("Invalid or missing M-Pesa shortcode.")

    parsed_callback = urlparse(callback_url)

    if parsed_callback.scheme != "https" or not parsed_callback.netloc:
        raise ValueError("M-Pesa callback must be a valid HTTPS URL.")

    if transaction_type not in (
        "CustomerPayBillOnline",
        "CustomerBuyGoodsOnline",
    ):
        raise ValueError("Invalid M-Pesa transaction type.")

    phone_number = normalize_phone(payment.phone_number)

    try:
        amount_decimal = Decimal(str(payment.amount))
    except (InvalidOperation, TypeError, ValueError) as error:
        raise ValueError("Invalid payment amount.") from error

    if not amount_decimal.is_finite() or amount_decimal <= 0:
        raise ValueError("Payment amount must be greater than zero.")

    if amount_decimal != amount_decimal.to_integral_value():
        raise ValueError("M-Pesa payments must use whole Kenyan shillings.")

    amount = int(amount_decimal)

    token = get_mpesa_access_token()
    password, timestamp = generate_mpesa_password()

    account_reference = f"GAS-{str(payment.order_id)[:8]}"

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
        "AccountReference": account_reference,
        "TransactionDesc": "GASLINK ORDER",
    }

    logger.info(
        "Sending STK Push: payment_id=%s amount=%s callback_host=%s",
        payment.pk,
        amount,
        parsed_callback.netloc,
    )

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
        logger.error("Daraja connection timed out: payment_id=%s", payment.pk)
        raise ValueError(
            "Could not establish a connection to Safaricom. "
            "Please try again later."
        ) from error

    except requests.exceptions.RequestException as error:
        logger.warning(
            "STK network error: payment_id=%s",
            payment.pk,
        )
        raise MpesaPaymentUncertainError(
            "The payment request encountered a network error. "
            "Check its status before retrying."
        ) from error

    try:
        result = response.json()
    except ValueError as error:
        if response.status_code >= 500:
            raise MpesaPaymentUncertainError(
                "Safaricom returned a server error."
            ) from error

        raise ValueError("Safaricom returned an invalid STK response.") from error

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
            f"Description: {result.get('errorMessage', 'Request rejected.')}"
        )

    if str(result.get("ResponseCode", "")) != "0":
        raise ValueError(
            result.get(
                "ResponseDescription",
                "Safaricom did not accept the STK request.",
            )
        )

    checkout_request_id = result.get("CheckoutRequestID")
    merchant_request_id = result.get("MerchantRequestID")

    if not checkout_request_id or not merchant_request_id:
        raise MpesaPaymentUncertainError(
            "Safaricom returned an incomplete STK response."
        )

    payment.phone_number = phone_number
    payment.merchant_request_id = merchant_request_id
    payment.checkout_request_id = checkout_request_id
    payment.status = Payment.Status.PENDING
    payment.result_code = ""
    payment.result_description = result.get(
        "ResponseDescription",
        "STK Push accepted. Awaiting customer confirmation.",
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
    order.save(update_fields=["payment_status", "updated_at"])

    logger.info(
        "STK Push accepted: payment_id=%s checkout_request_id=%s",
        payment.pk,
        checkout_request_id,
    )

    return result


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
        messages.error(request, "Payment cannot be made for a cancelled order.")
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

        messages.info(request, "This order has already been paid.")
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
        phone_number = form.cleaned_data.get("phone_number", "")

        try:
            order_amount = Decimal(str(order.total_amount))
        except (InvalidOperation, TypeError, ValueError):
            messages.error(request, "This order has an invalid payment amount.")
            return redirect("orders:order_list")

        if not order_amount.is_finite() or order_amount <= 0:
            messages.error(request, "This order has an invalid payment amount.")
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
                phone_number = normalize_phone(phone_number)
            except ValueError as error:
                messages.error(request, str(error))
                return render(
                    request,
                    "payment_page.html",
                    {"order": order, "form": form},
                )

        with transaction.atomic():
            locked_order = Order.objects.select_for_update().get(
                pk=order.pk,
                customer=request.user,
            )

            if locked_order.payment_status == Order.PaymentStatus.PAID:
                messages.info(request, "This order has already been paid.")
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
                phone_number=phone_number if method == Payment.Method.MPESA else "",
                status=(
                    Payment.Status.PENDING
                    if method == Payment.Method.COD
                    else Payment.Status.INITIATED
                ),
            )

            locked_order.payment_status = Order.PaymentStatus.PENDING
            locked_order.save(update_fields=["payment_status", "updated_at"])

        if method == Payment.Method.COD:
            messages.success(
                request,
                "Your order has been placed with Cash on Delivery.",
            )
            return redirect(
                "payments:success",
                payment_reference=payment.payment_reference,
            )

        try:
            initiate_mpesa_payment(payment)

            messages.success(
                request,
                "M-Pesa payment request sent. Check your phone and enter your PIN.",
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

            messages.error(request, f"Could not initiate M-Pesa payment: {error}")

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
        {"order": order, "form": form},
    )


# =========================================================
# EXTRACT SAFARICOM CALLBACK METADATA
# =========================================================

def extract_mpesa_metadata(stk_callback):
    callback_metadata = stk_callback.get("CallbackMetadata") or {}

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
# MPESA CALLBACK
# =========================================================

@csrf_exempt
@require_POST
def mpesa_callback(request):
    """
    Process the actual Safaricom STK Push callback.

    A payment is marked SUCCESS only after:
      - ResultCode is 0.
      - A receipt is supplied.
      - Amount matches the payment.
      - Phone number matches the payment.
      - Receipt has not already been used.
      - No other payment has already paid this order.

    After successful verification, activate the rider selected
    during checkout for this particular vendor order.
    """

    checkout_request_id = None

    try:
        if not request.body:
            logger.error("M-Pesa callback received an empty request body.")
            return JsonResponse(
                {"ResultCode": 1, "ResultDesc": "Empty callback body"},
                status=400,
            )

        try:
            callback = json.loads(request.body.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            logger.exception("M-Pesa callback contained invalid JSON.")
            return JsonResponse(
                {"ResultCode": 1, "ResultDesc": "Invalid JSON"},
                status=400,
            )

        if not isinstance(callback, dict):
            return JsonResponse(
                {"ResultCode": 1, "ResultDesc": "Invalid callback structure"},
                status=400,
            )

        body = callback.get("Body")

        if not isinstance(body, dict):
            logger.error("M-Pesa callback has no valid Body object.")
            return JsonResponse(
                {"ResultCode": 1, "ResultDesc": "Missing callback Body"},
                status=400,
            )

        stk_callback = body.get("stkCallback")

        if not isinstance(stk_callback, dict):
            logger.error("M-Pesa callback has no valid stkCallback object.")
            return JsonResponse(
                {"ResultCode": 1, "ResultDesc": "Missing STK callback"},
                status=400,
            )

        checkout_request_id = stk_callback.get("CheckoutRequestID")
        result_code = stk_callback.get("ResultCode")
        result_description = str(
            stk_callback.get("ResultDesc", "")
        )

        if not checkout_request_id or result_code is None:
            logger.error(
                "Callback missing required identifiers: checkout_request_id=%s",
                checkout_request_id,
            )
            return JsonResponse(
                {"ResultCode": 1, "ResultDesc": "Missing callback information"},
                status=400,
            )

        logger.info(
            "Safaricom callback received: checkout_request_id=%s result_code=%s",
            checkout_request_id,
            result_code,
        )

        # Find the payment using Safaricom's exact CheckoutRequestID.
        payment_id = Payment.objects.filter(
            checkout_request_id=checkout_request_id
        ).values_list("pk", flat=True).first()

        if not payment_id:
            logger.error(
                "No payment matches callback CheckoutRequestID: %s",
                checkout_request_id,
            )

            # Acknowledge the callback to Safaricom.
            return JsonResponse(
                {"ResultCode": 0, "ResultDesc": "Callback received"},
                status=200,
            )

        # Get the order ID before locking the order.
        order_id = Payment.objects.values_list(
            "order_id",
            flat=True,
        ).get(pk=payment_id)

        with transaction.atomic():

            # Lock the order first to serialize callbacks for its payments.
            order = Order.objects.select_for_update().get(pk=order_id)

            payment = Payment.objects.select_for_update().get(pk=payment_id)

            # Duplicate callback: payment was already processed.
            if payment.status == Payment.Status.SUCCESS:
                logger.info(
                    "Duplicate callback ignored for successful payment: %s",
                    payment.payment_reference,
                )

                return JsonResponse(
                    {"ResultCode": 0, "ResultDesc": "Already processed"},
                    status=200,
                )

            # Store the original Safaricom callback for auditing.
            payment.callback_data = callback
            payment.result_code = str(result_code)
            payment.result_description = result_description

            # -------------------------------------------------
            # SUCCESSFUL SAFARICOM RESULT
            # -------------------------------------------------

            if str(result_code).strip() == "0":

                metadata = extract_mpesa_metadata(stk_callback)

                receipt = metadata.get("MpesaReceiptNumber")
                callback_amount = metadata.get("Amount")
                callback_phone = metadata.get("PhoneNumber")

                logger.info(
                    "Successful callback details received: "
                    "checkout_request_id=%s receipt_present=%s "
                    "amount_present=%s phone_present=%s",
                    checkout_request_id,
                    bool(receipt),
                    callback_amount is not None,
                    callback_phone is not None,
                )

                # Verify receipt.
                if not receipt:
                    payment.status = Payment.Status.PENDING
                    payment.result_description = (
                        "Safaricom reported success, but the receipt "
                        "number was missing. Verification is required."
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

                    logger.error(
                        "Successful callback missing receipt: %s",
                        payment.payment_reference,
                    )

                    return JsonResponse(
                        {"ResultCode": 0, "ResultDesc": "Accepted for verification"},
                        status=200,
                    )

                receipt = str(receipt).strip()

                # Verify amount.
                try:
                    received_amount = Decimal(str(callback_amount))
                    expected_amount = Decimal(str(payment.amount))

                    valid_amount = (
                        received_amount.is_finite()
                        and expected_amount.is_finite()
                        and received_amount == expected_amount
                    )

                except (InvalidOperation, TypeError, ValueError):
                    valid_amount = False

                # Verify phone number.
                try:
                    valid_phone = (
                        normalize_phone(callback_phone)
                        == normalize_phone(payment.phone_number)
                    )
                except (ValueError, TypeError):
                    valid_phone = False

                if not valid_amount or not valid_phone:
                    payment.status = Payment.Status.PENDING
                    payment.result_description = (
                        "Safaricom reported success, but the amount "
                        "or phone number did not match this payment. "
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

                    logger.error(
                        "Callback verification mismatch: reference=%s "
                        "valid_amount=%s valid_phone=%s",
                        payment.payment_reference,
                        valid_amount,
                        valid_phone,
                    )

                    return JsonResponse(
                        {"ResultCode": 0, "ResultDesc": "Accepted for verification"},
                        status=200,
                    )

                # Prevent reuse of the same M-Pesa receipt.
                duplicate_receipt = Payment.objects.filter(
                    mpesa_receipt_number=receipt
                ).exclude(pk=payment.pk).exists()

                if duplicate_receipt:
                    payment.status = Payment.Status.PENDING
                    payment.result_description = (
                        "This M-Pesa receipt is already associated "
                        "with another payment. Manual verification is required."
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
                        "Duplicate M-Pesa receipt detected: %s",
                        receipt,
                    )

                    return JsonResponse(
                        {"ResultCode": 0, "ResultDesc": "Accepted for verification"},
                        status=200,
                    )

                # Prevent two successful payments for one order.
                another_successful_payment = Payment.objects.filter(
                    order=order,
                    status=Payment.Status.SUCCESS,
                ).exclude(pk=payment.pk).exists()

                if another_successful_payment:
                    payment.status = Payment.Status.PENDING
                    payment.result_description = (
                        "Another payment for this order is already successful. "
                        "This transaction requires manual verification."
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
                        {"ResultCode": 0, "ResultDesc": "Accepted for verification"},
                        status=200,
                    )

                # All verification passed. Mark payment successful.
                payment.status = Payment.Status.SUCCESS
                payment.mpesa_receipt_number = receipt
                payment.paid_at = payment.paid_at or timezone.now()
                payment.result_description = (
                    "M-Pesa payment completed successfully."
                )

                try:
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

                except IntegrityError:
                    logger.exception(
                        "Could not save M-Pesa receipt due to a database "
                        "integrity conflict. Reference=%s",
                        payment.payment_reference,
                    )
                    raise

                # Update the order after the payment is saved.
                order.payment_status = Order.PaymentStatus.PAID
                order.save(
                    update_fields=[
                        "payment_status",
                        "updated_at",
                    ]
                )

                # -------------------------------------------------
                # NEW: ASSIGN THE PRESELECTED RIDER AFTER PAYMENT
                # -------------------------------------------------
                #
                # This does not change the M-Pesa verification.
                # It runs only after all payment checks have passed.
                #
                # The rider must already have been selected during
                # checkout and stored on this order's Delivery record.
                #
                # Vendor deliveries are left unchanged.
                # COD payments do not reach this callback.
                # -------------------------------------------------

                activate_paid_delivery(order)

                logger.info(
                    "M-PESA PAYMENT SUCCESSFUL: reference=%s "
                    "receipt=%s order_id=%s",
                    payment.payment_reference,
                    receipt,
                    order.pk,
                )

            # -------------------------------------------------
            # FAILED SAFARICOM RESULT
            # -------------------------------------------------

            else:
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
                    "M-Pesa payment failed: reference=%s result_code=%s",
                    payment.payment_reference,
                    result_code,
                )

        return JsonResponse(
            {"ResultCode": 0, "ResultDesc": "Accepted"},
            status=200,
        )

    except Exception:
        logger.exception(
            "CRITICAL ERROR processing Safaricom callback. "
            "CheckoutRequestID=%s",
            checkout_request_id,
        )

        return JsonResponse(
            {"ResultCode": 1, "ResultDesc": "Callback processing failed"},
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
        ).strftime("%d %b %Y, %H:%M")

    is_successful = payment.status == Payment.Status.SUCCESS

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
        message = "Payment failed. Please check the payment details."
    else:
        message = "Waiting for Safaricom payment confirmation."

    return JsonResponse(
        {
            "success": is_successful,
            "failed": is_failed,
            "pending": is_pending,
            "status": payment.status,
            "order_payment_status": payment.order.payment_status,
            "receipt": payment.mpesa_receipt_number or "",
            "paid_at": paid_at,
            "result_description": payment.result_description or "",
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
