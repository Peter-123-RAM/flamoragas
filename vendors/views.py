
import logging
from functools import wraps
from django.core.exceptions import PermissionDenied, ValidationError
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.db.models import Q, Sum
from django.db.models.deletion import ProtectedError
from django.shortcuts import render, redirect, get_object_or_404
from django.utils.text import slugify
from django.views.decorators.http import require_POST

from .models import Vendor
from .forms import VendorRegistrationForm, VendorAccountForm

from products.models import Product
from orders.models import Order, OrderItem

from payments.models import (
    VendorRegistrationPayment,
    VendorRegistrationSettings,
)


User = get_user_model()

logger = logging.getLogger(__name__)


# ======================================================
# HELPER: GET THE LOGGED-IN USER'S VENDOR PROFILE
# ======================================================

def get_user_vendor(user):
    """
    Return the vendor profile belonging to a user.
    Return None when the user has no vendor profile.
    """

    if not user or not user.is_authenticated:
        return None

    try:
        return user.vendor
    except Vendor.DoesNotExist:
        return None


# ======================================================
# HELPER: GENERATE A UNIQUE INTERNAL USERNAME
# ======================================================

def generate_vendor_username(business_name):
    """
    Generate a unique Django username from the business name.
    """

    base_username = slugify(business_name).replace('-', '_')

    if not base_username:
        base_username = 'vendor'

    base_username = base_username[:150]

    username = base_username
    counter = 1

    while User.objects.filter(username__iexact=username).exists():

        suffix = f'_{counter}'

        username = (
            f'{base_username[:150 - len(suffix)]}{suffix}'
        )

        counter += 1

    return username


# ======================================================
# HELPER: STORE REGISTRATION PAYMENT REFERENCE
# ======================================================

def store_registration_payment_reference(request, payment):
    """
    Store the payment reference in the visitor's session.
    """

    request.session['vendor_registration_payment_reference'] = str(
        payment.payment_reference
    )

    request.session.modified = True


# ======================================================
# DECORATOR: REQUIRE AN APPROVED AND ACTIVE VENDOR
# ======================================================

def approved_vendor_required(view_func):

    @wraps(view_func)
    @login_required
    def wrapper(request, *args, **kwargs):

        vendor = get_user_vendor(request.user)

        if vendor is None:

            messages.warning(
                request,
                'Please register your business before accessing vendor services.'
            )

            return redirect('vendors:register')

        if vendor.status != Vendor.Status.APPROVED:

            messages.warning(
                request,
                'Your vendor registration payment has not yet been '
                'verified. Vendor services will become available '
                'after successful payment confirmation.'
            )

            return redirect('vendors:application_submitted')

        if not request.user.is_active:

            messages.error(
                request,
                'Your account is currently inactive. Please contact support.'
            )

            return redirect('accounts:login')

        return view_func(request, *args, **kwargs)

    return wrapper


# ======================================================
# HELPER: GET RESERVED PRODUCT QUANTITY
# ======================================================

def get_product_reserved_quantity(product):
    """
    Calculate the quantity committed to unfinished orders.

    Reserved quantities must not be treated as available stock
    when a vendor is reducing physical stock.
    """

    active_order_statuses = [
        Order.Status.PENDING,
        Order.Status.CONFIRMED,
        Order.Status.PROCESSING,
        Order.Status.READY,
    ]

    reserved_quantity = (
        OrderItem.objects
        .filter(
            product=product,
            order__status__in=active_order_statuses,
        )
        .exclude(
            order__delivery__status__in=[
                'FAILED',
                'CANCELLED',
            ]
        )
        .aggregate(
            total=Sum('quantity')
        )['total']
    )

    return reserved_quantity or 0


# ======================================================
# VENDOR REGISTRATION
# ======================================================

def vendor_register(request):
    """
    Register a new GASLINK KISII vendor.

    Registration process:

    1. Collect business information.
    2. Create an account when necessary.
    3. Create the vendor profile as PENDING.
    4. Retrieve the configured registration fee.
    5. Create a registration payment record.
    6. Initiate M-Pesa STK Push.
    7. Wait for Safaricom callback verification.

    Only a successfully verified payment can approve the vendor
    and activate a newly created vendor account.
    """

    registration_fee = (
        VendorRegistrationSettings.get_registration_fee()
    )

    existing_vendor = get_user_vendor(request.user)

    # --------------------------------------------------
    # PREVENT DUPLICATE VENDOR REGISTRATION
    # --------------------------------------------------

    if existing_vendor:

        if existing_vendor.status == Vendor.Status.APPROVED:

            messages.info(
                request,
                'Your business is already registered and approved.'
            )

            return redirect('vendors:dashboard')

        messages.info(
            request,
            'You already have a vendor registration. '
            'Please check your existing registration payment.'
        )

        return redirect('vendors:application_submitted')

    # --------------------------------------------------
    # RESTRICT RIDER AND ADMIN ACCOUNTS
    # --------------------------------------------------

    if request.user.is_authenticated:

        if request.user.role in ['RIDER', 'ADMIN']:

            messages.error(
                request,
                'This account is not permitted to register as a vendor.'
            )

            return redirect('accounts:profile')

    # --------------------------------------------------
    # PROCESS REGISTRATION FORM
    # --------------------------------------------------

    if request.method == 'POST':

        vendor_form = VendorRegistrationForm(request.POST)

        if request.user.is_authenticated:

            account_form = None
            account_is_valid = True

        else:

            account_form = VendorAccountForm(request.POST)
            account_is_valid = account_form.is_valid()

        vendor_is_valid = vendor_form.is_valid()

        if account_is_valid and vendor_is_valid:

            try:

                # --------------------------------------
                # CREATE ACCOUNT, VENDOR AND PAYMENT
                # --------------------------------------

                with transaction.atomic():

                    if not request.user.is_authenticated:

                        business_name = vendor_form.cleaned_data[
                            'business_name'
                        ]

                        username = generate_vendor_username(
                            business_name
                        )

                        user = User.objects.create_user(
                            username=username,
                            email=account_form.cleaned_data['email'],
                            password=account_form.cleaned_data['password1'],
                            first_name=account_form.cleaned_data['first_name'],
                            last_name=account_form.cleaned_data['last_name'],
                            role=User.Role.VENDOR,
                            is_active=False,
                        )

                    else:

                        # Existing customer account.
                        # Role remains unchanged until payment succeeds.
                        user = request.user

                    # ----------------------------------
                    # CREATE VENDOR PROFILE
                    # ----------------------------------

                    vendor = vendor_form.save(commit=False)

                    vendor.owner = user
                    vendor.status = Vendor.Status.PENDING

                    vendor.save()

                    # ----------------------------------
                    # GET CONFIGURED REGISTRATION FEE
                    # ----------------------------------

                    registration_fee = (
                        VendorRegistrationSettings.get_registration_fee()
                    )

                    # ----------------------------------
                    # CREATE REGISTRATION PAYMENT
                    # ----------------------------------

                    registration_payment = (
                        VendorRegistrationPayment.objects.create(
                            vendor=vendor,
                            amount=registration_fee,
                            currency='KES',
                            phone_number=vendor.phone_number,
                            status=VendorRegistrationPayment.Status.INITIATED,
                            result_description=(
                                'Vendor registration created. '
                                'Awaiting M-Pesa STK Push.'
                            ),
                        )
                    )

                # --------------------------------------
                # STORE PAYMENT REFERENCE
                # --------------------------------------

                store_registration_payment_reference(
                    request,
                    registration_payment
                )

                fee_display = (
                    f'KSh {registration_payment.amount:,.2f}'
                )

                # --------------------------------------
                # INITIATE M-PESA STK PUSH
                # --------------------------------------

                from payments.views import (
                    initiate_vendor_registration_payment,
                    MpesaPaymentUncertainError,
                )

                try:

                    initiate_vendor_registration_payment(
                        registration_payment
                    )

                    messages.success(
                        request,
                        f'Your business registration has been received. '
                        f'An M-Pesa payment prompt for {fee_display} '
                        f'has been sent to your business phone. '
                        f'Enter your M-Pesa PIN to complete registration.'
                    )

                    return redirect(
                        'vendors:application_submitted'
                    )

                except MpesaPaymentUncertainError as error:

                    # The request may have reached Safaricom.
                    # Do not mark it as failed or initiate another
                    # STK request automatically.

                    registration_payment.result_description = str(error)

                    registration_payment.save(
                        update_fields=[
                            'result_description',
                            'updated_at',
                        ]
                    )

                    logger.warning(
                        'Vendor registration STK status uncertain. '
                        'Vendor ID: %s, Payment reference: %s',
                        vendor.pk,
                        registration_payment.payment_reference,
                    )

                    messages.warning(
                        request,
                        'Your M-Pesa payment request could not be '
                        'confirmed immediately. Please check your '
                        'phone for an M-Pesa prompt or confirmation '
                        'message. Do not submit another registration.'
                    )

                    return redirect(
                        'vendors:application_submitted'
                    )

                except ValueError as error:

                    # Definite validation or initiation failure.
                    # Vendor remains PENDING and inactive.

                    registration_payment.status = (
                        VendorRegistrationPayment.Status.FAILED
                    )

                    registration_payment.result_description = str(error)

                    registration_payment.save(
                        update_fields=[
                            'status',
                            'result_description',
                            'updated_at',
                        ]
                    )

                    logger.warning(
                        'Vendor registration STK initiation failed. '
                        'Vendor ID: %s, Error: %s',
                        vendor.pk,
                        error,
                    )

                    messages.error(
                        request,
                        f'We could not initiate your {fee_display} '
                        f'M-Pesa registration payment. Your vendor '
                        f'account has not been activated. Please '
                        f'contact GASLINK support for assistance.'
                    )

                    return redirect(
                        'vendors:application_submitted'
                    )

                except Exception as error:

                    # Unexpected errors after payment creation are
                    # treated as uncertain. The STK request might
                    # already have reached the payment provider.

                    logger.exception(
                        'Unexpected vendor registration STK error. '
                        'Vendor ID: %s, Payment reference: %s',
                        vendor.pk,
                        registration_payment.payment_reference,
                    )

                    registration_payment.result_description = (
                        'Payment initiation status requires verification. '
                        f'Details: {str(error)}'
                    )

                    registration_payment.save(
                        update_fields=[
                            'result_description',
                            'updated_at',
                        ]
                    )

                    messages.warning(
                        request,
                        'We could not confirm the status of your payment '
                        'request. Please check your M-Pesa messages and '
                        'contact GASLINK support before attempting another '
                        'payment.'
                    )

                    return redirect(
                        'vendors:application_submitted'
                    )

            except IntegrityError:

                logger.exception(
                    'Integrity error during vendor registration.'
                )

                messages.error(
                    request,
                    'We could not complete your registration because '
                    'some registration information is already in use. '
                    'Please review your details.'
                )

            except Exception:

                logger.exception(
                    'Unexpected error during vendor registration.'
                )

                messages.error(
                    request,
                    'An unexpected error occurred while processing '
                    'your registration. Please try again or contact support.'
                )

        else:

            messages.error(
                request,
                'Please correct the errors highlighted below.'
            )

    # --------------------------------------------------
    # DISPLAY REGISTRATION FORMS
    # --------------------------------------------------

    else:

        vendor_form = VendorRegistrationForm(
            initial={
                'email': (
                    request.user.email
                    if request.user.is_authenticated
                    else ''
                ),

                'phone_number': (
                    request.user.phone_number
                    if request.user.is_authenticated
                    else ''
                ),

                'town': (
                    (request.user.city or 'Kisii')
                    if request.user.is_authenticated
                    else 'Kisii'
                ),

                'county': 'Kisii County',
            }
        )

        if request.user.is_authenticated:
            account_form = None
        else:
            account_form = VendorAccountForm()

    return render(
        request,
        'vendor_register.html',
        {
            'form': vendor_form,
            'account_form': account_form,
            'page_title': 'Register Your Business',
            'is_edit': False,
            'is_new_vendor': not request.user.is_authenticated,
            'registration_fee': registration_fee,
        }
    )


# ======================================================
# VENDOR APPLICATION AND PAYMENT STATUS PAGE
# ======================================================

def vendor_application_submitted(request):
    """
    Display vendor registration and payment information.

    New vendors can access this page without logging in.
    Their payment reference is retrieved from the session.
    """

    registration_payment = None
    vendor = get_user_vendor(request.user)

    payment_reference = request.session.get(
        'vendor_registration_payment_reference'
    )

    if payment_reference:

        registration_payment = (
            VendorRegistrationPayment.objects.filter(
                payment_reference=payment_reference
            )
            .select_related('vendor', 'vendor__owner')
            .first()
        )

        # Do not expose another user's payment information.
        if registration_payment:

            if registration_payment.vendor.owner_id != (
                request.user.pk if request.user.is_authenticated else None
            ):

                # Anonymous visitors can access only the payment
                # reference stored in their own session.
                if request.user.is_authenticated:
                    registration_payment = None

    elif vendor:

        registration_payment = (
            VendorRegistrationPayment.objects.filter(
                vendor=vendor
            )
            .order_by('-created_at')
            .first()
        )

    return render(
        request,
        'vendor_application_submitted.html',
        {
            'vendor': vendor,
            'registration_payment': registration_payment,
        }
    )


# ======================================================
# VENDOR BUSINESS PROFILE
# ======================================================

@login_required
def vendor_profile(request):

    vendor = get_user_vendor(request.user)

    if vendor is None:

        messages.info(
            request,
            'You have not registered your business yet.'
        )

        return redirect('vendors:register')

    products = Product.objects.filter(
        vendor=vendor
    ).select_related(
        'category'
    ).order_by(
        '-created_at'
    )

    all_orders = Order.objects.filter(
        vendor=vendor
    )

    recent_orders = all_orders.select_related(
        'customer'
    ).order_by(
        '-created_at'
    )[:5]

    context = {
        'vendor': vendor,
        'products': products,
        'recent_orders': recent_orders,
        'product_count': products.count(),
        'order_count': all_orders.count(),

        'available_products': products.filter(
            is_available=True,
            stock_quantity__gt=0
        ).count(),

        'pending_orders': all_orders.filter(
            status=Order.Status.PENDING
        ).count(),

        'map_location': vendor.map_directions_url,
    }

    return render(
        request,
        'vendor_profile.html',
        context
    )


# ======================================================
# EDIT VENDOR BUSINESS PROFILE
# ======================================================

@login_required
def vendor_edit(request):

    vendor = get_user_vendor(request.user)

    if vendor is None:

        messages.warning(
            request,
            'Please register your business before editing a profile.'
        )

        return redirect('vendors:register')

    if request.method == 'POST':

        form = VendorRegistrationForm(
            request.POST,
            instance=vendor
        )

        if form.is_valid():

            form.save()

            messages.success(
                request,
                'Your business information and location have been updated successfully.'
            )

            return redirect('vendors:profile')

        messages.error(
            request,
            'Please correct the errors highlighted below.'
        )

    else:

        form = VendorRegistrationForm(
            instance=vendor
        )

    return render(
        request,
        'vendor_register.html',
        {
            'form': form,
            'vendor': vendor,
            'is_edit': True,
            'is_new_vendor': False,
            'account_form': None,
            'page_title': 'Edit Business Profile',
        }
    )


# ======================================================
# VENDOR DASHBOARD
# ======================================================

@approved_vendor_required
def vendor_dashboard(request):

    vendor = get_user_vendor(request.user)

    products = Product.objects.filter(
        vendor=vendor
    ).select_related(
        'category'
    )

    orders = Order.objects.filter(
        vendor=vendor
    )

    context = {
        'vendor': vendor,

        # PRODUCT STATISTICS

        'products': products,

        'product_count': products.count(),

        'available_products': products.filter(
            is_available=True,
            stock_quantity__gt=0
        ).count(),

        'out_of_stock_products': products.filter(
            stock_quantity__lte=0
        ).count(),

        'unavailable_products': products.filter(
            is_available=False
        ).count(),

        # ORDER STATISTICS

        'orders': orders.select_related(
            'customer'
        ).order_by('-created_at')[:5],

        'order_count': orders.count(),

        'pending_orders': orders.filter(
            status=Order.Status.PENDING
        ).count(),

        'confirmed_orders': orders.filter(
            status=Order.Status.CONFIRMED
        ).count(),

        'processing_orders': orders.filter(
            status=Order.Status.PROCESSING
        ).count(),

        'completed_orders': orders.filter(
            status=Order.Status.COMPLETED
        ).count(),

        # BUSINESS LOCATION

        'map_location': vendor.map_directions_url,
    }

    return render(
        request,
        'vendor_dashboard.html',
        context
    )


# ======================================================
# VENDOR: UPDATE PRODUCT STOCK
# ======================================================

@approved_vendor_required
@require_POST
def update_product_stock(request, product_id):
    """
    Allow an approved vendor to update their own product stock.

    The vendor submits the new physical stock quantity.

    Stock cannot be reduced below quantities already committed
    to unfinished orders.

    This view does not deduct stock for completed deliveries.
    Delivery completion remains responsible for that operation.
    """

    try:
        new_stock = int(request.POST.get('stock_quantity', ''))

    except (TypeError, ValueError):

        messages.error(
            request,
            'Please enter a valid stock quantity.'
        )

        return redirect('vendors:dashboard')

    if new_stock < 0:

        messages.error(
            request,
            'Stock quantity cannot be negative.'
        )

        return redirect('vendors:dashboard')

    vendor = get_user_vendor(request.user)

    try:

        with transaction.atomic():

            product = get_object_or_404(
                Product.objects.select_for_update(),
                pk=product_id,
                vendor=vendor
            )

            reserved_quantity = get_product_reserved_quantity(
                product
            )

            if new_stock < reserved_quantity:

                raise ValidationError(
                    f'You cannot set stock below {reserved_quantity} '
                    'units because that quantity is already committed '
                    'to unfinished customer orders.'
                )

            product.stock_quantity = new_stock

            product.save(
                update_fields=[
                    'stock_quantity',
                    'updated_at',
                ]
            )

        messages.success(
            request,
            f'Stock for {product.name} updated successfully. '
            f'Physical stock: {new_stock}.'
        )

    except ValidationError as error:

        messages.error(
            request,
            ' '.join(error.messages)
        )

    except Product.DoesNotExist:

        messages.error(
            request,
            'The selected product could not be found.'
        )

    except Exception:

        logger.exception(
            'Error updating stock for vendor product %s.',
            product_id
        )

        messages.error(
            request,
            'An error occurred while updating product stock.'
        )

    return redirect('vendors:dashboard')


# ======================================================
# VENDOR: REMOVE PRODUCT FROM SALE / RESTORE PRODUCT
# ======================================================

@approved_vendor_required
@require_POST
def toggle_product_availability(request, product_id):
    """
    Allow an approved vendor to remove their own product from sale
    or restore it when they want to sell it again.

    A product with zero stock cannot be restored to sale.
    """

    vendor = get_user_vendor(request.user)

    try:

        with transaction.atomic():

            product = get_object_or_404(
                Product.objects.select_for_update(),
                pk=product_id,
                vendor=vendor
            )

            if product.is_available:

                product.is_available = False

                product.save(
                    update_fields=[
                        'is_available',
                        'updated_at',
                    ]
                )

                messages.success(
                    request,
                    f'{product.name} has been removed from sale. '
                    'Your product and its order history have been retained.'
                )

            else:

                if product.stock_quantity < 1:

                    messages.error(
                        request,
                        'This product has no stock. Add stock before '
                        'putting it back on sale.'
                    )

                    return redirect('vendors:dashboard')

                product.is_available = True

                product.save(
                    update_fields=[
                        'is_available',
                        'updated_at',
                    ]
                )

                messages.success(
                    request,
                    f'{product.name} is now available for sale.'
                )

    except Product.DoesNotExist:

        messages.error(
            request,
            'The selected product could not be found.'
        )

    except Exception:

        logger.exception(
            'Error changing availability for vendor product %s.',
            product_id
        )

        messages.error(
            request,
            'An error occurred while changing product availability.'
        )

    return redirect('vendors:dashboard')


# ======================================================
# VENDOR: DELETE PRODUCT
# ======================================================

@approved_vendor_required
@require_POST
def delete_vendor_product(request, product_id):
    """
    Permanently delete a vendor's own product when allowed.

    Products referenced by order history are protected by the
    OrderItem foreign key and must not be deleted.

    Such products should be removed from sale instead.
    """

    vendor = get_user_vendor(request.user)

    try:

        with transaction.atomic():

            product = get_object_or_404(
                Product.objects.select_for_update(),
                pk=product_id,
                vendor=vendor
            )

            product_name = product.name

            product.delete()

        messages.success(
            request,
            f'{product_name} was permanently deleted.'
        )

    except ProtectedError:

        messages.error(
            request,
            'This product cannot be deleted because it is linked '
            'to existing customer orders. Remove it from sale instead '
            'to preserve your order history.'
        )

    except Product.DoesNotExist:

        messages.error(
            request,
            'The selected product could not be found.'
        )

    except Exception:

        logger.exception(
            'Error deleting vendor product %s.',
            product_id
        )

        messages.error(
            request,
            'An error occurred while deleting this product.'
        )

    return redirect('vendors:dashboard')


# ======================================================
# CUSTOMER: SEARCH AND DISCOVER APPROVED VENDORS
# ======================================================

def vendor_list(request):

    search_query = request.GET.get(
        'q',
        ''
    ).strip()

    vendors = Vendor.objects.filter(
        status=Vendor.Status.APPROVED
    )

    if search_query:

        matching_product_vendor_ids = Product.objects.filter(
            vendor__status=Vendor.Status.APPROVED,
            is_available=True,
            stock_quantity__gt=0
        ).filter(
            Q(name__icontains=search_query) |
            Q(brand__icontains=search_query)
        ).values_list(
            'vendor_id',
            flat=True
        ).distinct()

        vendors = vendors.filter(
            Q(business_name__icontains=search_query) |
            Q(town__icontains=search_query) |
            Q(county__icontains=search_query) |
            Q(address__icontains=search_query) |
            Q(landmark__icontains=search_query) |
            Q(id__in=matching_product_vendor_ids)
        )

    vendors = vendors.order_by(
        'business_name'
    ).distinct()

    return render(
        request,
        'vendor_list.html',
        {
            'vendors': vendors,
            'search_query': search_query,
        }
    )


# ======================================================
# VENDOR: MANAGE CUSTOMER ORDERS
# ======================================================

@approved_vendor_required
def vendor_orders(request):

    vendor = get_user_vendor(request.user)

    orders = Order.objects.filter(
        vendor=vendor
    ).select_related(
        'customer'
    ).prefetch_related(
        'items'
    ).order_by(
        '-created_at'
    )

    context = {
        'vendor': vendor,
        'orders': orders,
        'order_count': orders.count(),

        'pending_orders_count': orders.filter(
            status=Order.Status.PENDING
        ).count(),

        'completed_orders_count': orders.filter(
            status=Order.Status.COMPLETED
        ).count(),
    }

    return render(
        request,
        'vendor_orders.html',
        context
    )
