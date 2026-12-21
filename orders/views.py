
import logging

from collections import defaultdict
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q, Sum
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from products.models import Product
from vendors.models import Vendor

from .forms import CheckoutForm
from .models import Order, OrderItem


User = get_user_model()

logger = logging.getLogger(__name__)


# =========================================================
# CART CONFIGURATION
# =========================================================

CART_SESSION_ID = 'gaslink_cart'


# =========================================================
# STOCK AVAILABILITY HELPERS
# =========================================================

def get_reserved_quantities(product_ids):
    """
    Calculate stock reserved by unfinished orders.

    Stock is NOT deducted during checkout.

    Instead:
        Physical stock = stock_quantity
        Reserved stock = quantities in unfinished orders
        Available stock = physical stock - reserved stock

    Completed orders no longer reserve stock because their
    quantities have already been deducted during delivery.

    Failed and cancelled orders/deliveries release reservations.
    """

    if not product_ids:
        return {}

    active_order_statuses = [
        Order.Status.PENDING,
        Order.Status.CONFIRMED,
        Order.Status.PROCESSING,
        Order.Status.READY,
    ]

    inactive_payment_statuses = [
        Order.PaymentStatus.FAILED,
        Order.PaymentStatus.REFUNDED,
    ]

    reserved_items = (
        OrderItem.objects
        .filter(
            product_id__in=product_ids,
            order__status__in=active_order_statuses,
        )
        .exclude(
            order__payment_status__in=inactive_payment_statuses
        )
        .filter(
            Q(order__delivery__isnull=True)
            | ~Q(
                order__delivery__status__in=[
                    'FAILED',
                    'CANCELLED',
                ]
            )
        )
        .values('product_id')
        .annotate(
            reserved_quantity=Sum('quantity')
        )
    )

    return {
        item['product_id']: item['reserved_quantity'] or 0
        for item in reserved_items
    }


def get_available_stock(product, reserved_quantities=None):
    """
    Calculate stock available for new customer orders.

    Available stock = physical stock - reserved stock.
    """

    if reserved_quantities is None:
        reserved_quantities = get_reserved_quantities(
            [product.pk]
        )

    reserved = reserved_quantities.get(product.pk, 0)

    return max(
        product.stock_quantity - reserved,
        0
    )


# =========================================================
# CART HELPERS
# =========================================================

def get_cart(request):
    """Retrieve the customer's shopping cart from the session."""

    cart = request.session.get(CART_SESSION_ID, {})

    return cart if isinstance(cart, dict) else {}


def get_cart_products(cart):
    """
    Retrieve available products and calculate cart totals.

    Products are grouped by vendor because each vendor receives
    a separate order and delivery during checkout.
    """

    product_ids = []

    for product_id in cart.keys():
        try:
            product_ids.append(int(product_id))
        except (TypeError, ValueError):
            continue

    products = Product.objects.filter(
        id__in=product_ids,
        is_available=True,
        stock_quantity__gt=0,
        vendor__status=Vendor.Status.APPROVED,
    ).select_related(
        'vendor',
        'category',
    )

    product_map = {
        product.id: product
        for product in products
    }

    reserved_quantities = get_reserved_quantities(
        list(product_map.keys())
    )

    cart_items = []
    vendor_groups = defaultdict(list)
    subtotal = Decimal('0.00')

    for product_id, quantity in cart.items():

        try:
            product = product_map.get(int(product_id))
            quantity = int(quantity)

        except (TypeError, ValueError):
            continue

        if not product or quantity < 1:
            continue

        available_quantity = get_available_stock(
            product,
            reserved_quantities,
        )

        if available_quantity < 1:
            continue

        line_total = product.price * quantity

        item = {
            'product': product,
            'quantity': quantity,
            'line_total': line_total,
            'available_quantity': available_quantity,
        }

        cart_items.append(item)

        vendor_groups[product.vendor].append(item)

        subtotal += line_total

    return cart_items, vendor_groups, subtotal


# =========================================================
# SHOPPING CART
# =========================================================

def cart_view(request):

    cart = get_cart(request)

    cart_items, vendor_groups, subtotal = get_cart_products(cart)

    valid_ids = {
        str(item['product'].id)
        for item in cart_items
    }

    cleaned_cart = {
        key: value
        for key, value in cart.items()
        if key in valid_ids
    }

    if cleaned_cart != cart:
        request.session[CART_SESSION_ID] = cleaned_cart
        request.session.modified = True

    context = {
        'cart_items': cart_items,
        'vendor_groups': dict(vendor_groups),
        'subtotal': subtotal,
        'cart_count': sum(
            item['quantity']
            for item in cart_items
        ),
    }

    return render(request, 'cart.html', context)


# =========================================================
# ADD PRODUCT TO CART
# =========================================================

@require_POST
def add_to_cart(request, product_id):

    product = get_object_or_404(
        Product.objects.select_related('vendor'),
        pk=product_id,
        is_available=True,
        vendor__status=Vendor.Status.APPROVED,
    )

    cart = get_cart(request)

    product_key = str(product.id)

    available_quantity = get_available_stock(product)

    if available_quantity < 1:
        messages.error(
            request,
            'This product is currently out of stock.'
        )

        return redirect(
            'products:detail',
            pk=product.pk,
        )

    try:
        quantity = int(request.POST.get('quantity', 1))
    except (TypeError, ValueError):
        quantity = 1

    if quantity < 1:
        quantity = 1

    try:
        current_quantity = int(cart.get(product_key, 0))
    except (TypeError, ValueError):
        current_quantity = 0

    new_quantity = current_quantity + quantity

    if new_quantity > available_quantity:
        messages.error(
            request,
            f'Only {available_quantity} units are currently available.'
        )

        return redirect('orders:cart')

    cart[product_key] = new_quantity

    request.session[CART_SESSION_ID] = cart
    request.session.modified = True

    messages.success(
        request,
        f'{product.name} added to your cart.'
    )

    return redirect('orders:cart')


# =========================================================
# UPDATE CART
# =========================================================

@require_POST
def update_cart(request, product_id):

    cart = get_cart(request)

    product_key = str(product_id)

    if product_key not in cart:
        messages.error(
            request,
            'This product is not in your cart.'
        )

        return redirect('orders:cart')

    try:
        quantity = int(request.POST.get('quantity', 1))
    except (TypeError, ValueError):
        messages.error(
            request,
            'Enter a valid quantity.'
        )

        return redirect('orders:cart')

    product = get_object_or_404(
        Product.objects.select_related('vendor'),
        pk=product_id,
        is_available=True,
        vendor__status=Vendor.Status.APPROVED,
    )

    available_quantity = get_available_stock(product)

    if quantity < 1:
        messages.error(
            request,
            'Quantity must be at least 1.'
        )

    elif quantity > available_quantity:
        messages.error(
            request,
            f'Only {available_quantity} units are available.'
        )

    else:
        cart[product_key] = quantity

        request.session[CART_SESSION_ID] = cart
        request.session.modified = True

        messages.success(
            request,
            'Cart updated successfully.'
        )

    return redirect('orders:cart')


# =========================================================
# REMOVE PRODUCT FROM CART
# =========================================================

@require_POST
def remove_from_cart(request, product_id):

    cart = get_cart(request)

    product_key = str(product_id)

    if product_key in cart:
        del cart[product_key]

        request.session[CART_SESSION_ID] = cart
        request.session.modified = True

        messages.success(
            request,
            'Product removed from your cart.'
        )

    return redirect('orders:cart')


# =========================================================
# CHECKOUT HELPERS
# =========================================================

def get_checkout_order_data(form):
    """
    Build Order fields from validated checkout information.

    GPS fields are included only when they exist on the Order model.
    """

    cleaned_data = form.cleaned_data

    order_data = {
        'recipient_name': cleaned_data['recipient_name'],
        'delivery_phone': cleaned_data['delivery_phone'],
        'delivery_address': cleaned_data['delivery_address'],
        'delivery_town': cleaned_data['delivery_town'],
        'delivery_notes': cleaned_data.get('delivery_notes', ''),
        'delivery_method': cleaned_data.get(
            'delivery_method',
            Order.DeliveryMethod.RIDER,
        ),
    }

    order_field_names = {
        field.name
        for field in Order._meta.concrete_fields
    }

    for coordinate_field in (
        'delivery_latitude',
        'delivery_longitude',
    ):
        if coordinate_field in order_field_names:
            order_data[coordinate_field] = cleaned_data.get(
                coordinate_field
            )

    return order_data


def get_selected_rider(form, vendor):
    """
    Retrieve the rider selected for a particular vendor.

    Each vendor has its own dynamic checkout field.
    """

    field_name = form.rider_field_names.get(vendor.pk)

    if not field_name:
        return None

    return form.cleaned_data.get(field_name)


def validate_selected_rider(rider):
    """
    Recheck the rider against the database.

    This prevents assigning an inactive account or an account
    whose role is no longer RIDER.
    """

    if rider is None:
        raise ValidationError(
            'Please select a delivery rider.'
        )

    try:
        verified_rider = User.objects.select_for_update().get(
            pk=rider.pk,
            role='RIDER',
            is_active=True,
        )

    except User.DoesNotExist:
        raise ValidationError(
            'The selected rider is no longer available. '
            'Please select another active GASLINK rider.'
        )

    return verified_rider


# =========================================================
# PAID ORDER DELIVERY ACTIVATION
# =========================================================

def activate_paid_delivery(order):
    """
    Activate a rider delivery after successful payment.

    Payment processing remains responsible for verifying payment
    and updating the order's payment status.

    This function only activates the delivery after payment succeeds.
    """

    from deliveries.models import Delivery

    try:
        with transaction.atomic():

            locked_order = Order.objects.select_for_update().get(
                pk=order.pk
            )

            if (
                locked_order.payment_status
                != Order.PaymentStatus.PAID
            ):
                logger.warning(
                    'Delivery activation skipped for order %s: '
                    'order is not marked as paid.',
                    locked_order.pk,
                )

                return False

            if (
                locked_order.delivery_method
                != Order.DeliveryMethod.RIDER
            ):
                logger.info(
                    'Delivery activation skipped for order %s: '
                    'delivery is managed by the vendor.',
                    locked_order.pk,
                )

                return False

            try:
                delivery = Delivery.objects.select_for_update().get(
                    order=locked_order
                )

            except Delivery.DoesNotExist:
                logger.error(
                    'Delivery activation failed for order %s: '
                    'no delivery record exists.',
                    locked_order.pk,
                )

                return False

            if delivery.status == Delivery.Status.ASSIGNED:
                logger.info(
                    'Delivery %s for order %s is already assigned.',
                    delivery.pk,
                    locked_order.pk,
                )

                return True

            if delivery.status != Delivery.Status.PENDING:
                logger.warning(
                    'Delivery activation skipped for order %s: '
                    'unexpected delivery status %s.',
                    locked_order.pk,
                    delivery.status,
                )

                return False

            selected_rider = delivery.rider

            if selected_rider is None:
                logger.error(
                    'Delivery activation failed for order %s: '
                    'no rider was selected during checkout.',
                    locked_order.pk,
                )

                return False

            try:
                selected_rider = User.objects.get(
                    pk=selected_rider.pk,
                    role='RIDER',
                    is_active=True,
                )

            except User.DoesNotExist:
                logger.error(
                    'Delivery activation failed for order %s: '
                    'selected rider is inactive or no longer a rider.',
                    locked_order.pk,
                )

                return False

            delivery.assign_rider(selected_rider)

            logger.info(
                'Delivery %s successfully activated for order %s. '
                'Assigned rider: %s.',
                delivery.pk,
                locked_order.pk,
                selected_rider.username,
            )

            return True

    except (ValidationError, IntegrityError):
        logger.exception(
            'Delivery activation encountered a validation or '
            'database error for order %s.',
            order.pk,
        )

        return False

    except Exception:
        logger.exception(
            'Unexpected error while activating delivery for order %s.',
            order.pk,
        )

        return False


# =========================================================
# CHECKOUT
# =========================================================

@login_required
def checkout(request):

    cart = get_cart(request)

    if not cart:
        messages.warning(
            request,
            'Your shopping cart is empty.'
        )

        return redirect('orders:cart')

    cart_items, vendor_groups, subtotal = get_cart_products(cart)

    if not cart_items:
        request.session[CART_SESSION_ID] = {}
        request.session.modified = True

        messages.error(
            request,
            'Your cart contains no currently available products.'
        )

        return redirect('orders:cart')

    vendor_groups = dict(vendor_groups)

    initial_data = {
        'recipient_name': (
            request.user.get_full_name()
            or request.user.username
        ),
        'delivery_phone': getattr(
            request.user,
            'phone_number',
            '',
        ),
        'delivery_town': (
            getattr(request.user, 'city', '')
            or 'Kisii'
        ),
    }

    # -----------------------------------------------------
    # INITIALIZE FORM
    # -----------------------------------------------------

    if request.method == 'POST':
        form = CheckoutForm(
            request.POST,
            vendor_groups=vendor_groups,
        )

    else:
        form = CheckoutForm(
            initial=initial_data,
            vendor_groups=vendor_groups,
        )

    # -----------------------------------------------------
    # PROCESS CHECKOUT
    # -----------------------------------------------------

    if request.method == 'POST' and form.is_valid():

        created_orders = []

        try:
            from deliveries.models import Delivery

            with transaction.atomic():

                # -----------------------------------------
                # LOCK PRODUCTS IN A CONSISTENT ORDER
                # -----------------------------------------

                product_ids = sorted({
                    item['product'].id
                    for item in cart_items
                })

                locked_products = (
                    Product.objects
                    .select_for_update()
                    .filter(id__in=product_ids)
                    .select_related('vendor')
                    .order_by('id')
                )

                locked_map = {
                    product.id: product
                    for product in locked_products
                }

                # -----------------------------------------
                # CALCULATE EXISTING RESERVATIONS
                # -----------------------------------------

                reserved_quantities = get_reserved_quantities(
                    product_ids
                )

                # -----------------------------------------
                # VALIDATE PRODUCTS AND AVAILABLE STOCK
                # -----------------------------------------

                validated_items = []

                for cart_item in cart_items:

                    product_id = cart_item['product'].id
                    quantity = cart_item['quantity']

                    product = locked_map.get(product_id)

                    if not product:
                        raise ValidationError(
                            'One or more products no longer exist. '
                            'Please review your cart.'
                        )

                    if (
                        not product.is_available
                        or product.vendor.status != Vendor.Status.APPROVED
                    ):
                        raise ValidationError(
                            f'{product.name} is no longer available.'
                        )

                    if quantity < 1:
                        raise ValidationError(
                            f'Invalid quantity for {product.name}.'
                        )

                    available_quantity = get_available_stock(
                        product,
                        reserved_quantities,
                    )

                    if quantity > available_quantity:
                        raise ValidationError(
                            f'Insufficient available stock for '
                            f'{product.name}. Available quantity: '
                            f'{available_quantity}. Please update your cart.'
                        )

                    if product.price <= Decimal('0.00'):
                        raise ValidationError(
                            f'{product.name} has an invalid selling price.'
                        )

                    validated_items.append(
                        (product, quantity)
                    )

                # -----------------------------------------
                # GROUP PRODUCTS BY VENDOR
                # -----------------------------------------

                grouped_items = defaultdict(list)

                for product, quantity in validated_items:
                    grouped_items[product.vendor_id].append(
                        (product, quantity)
                    )

                # -----------------------------------------
                # SHARED CHECKOUT INFORMATION
                # -----------------------------------------

                order_data = get_checkout_order_data(form)

                delivery_method = order_data['delivery_method']

                # -----------------------------------------
                # CREATE ONE ORDER PER VENDOR
                # -----------------------------------------

                for vendor_id, items in grouped_items.items():

                    vendor = items[0][0].vendor

                    # -------------------------------------
                    # CALCULATE VENDOR SUBTOTAL
                    # -------------------------------------

                    order_subtotal = sum(
                        (
                            product.price * quantity
                            for product, quantity in items
                        ),
                        Decimal('0.00'),
                    )

                    delivery_fee = Decimal('0.00')

                    order_total = order_subtotal + delivery_fee

                    if order_total <= Decimal('0.00'):
                        raise ValidationError(
                            'The order total must be greater than zero.'
                        )

                    # -------------------------------------
                    # VALIDATE SELECTED RIDER
                    # -------------------------------------

                    selected_rider = None

                    if delivery_method == Order.DeliveryMethod.RIDER:

                        selected_rider = get_selected_rider(
                            form,
                            vendor,
                        )

                        selected_rider = validate_selected_rider(
                            selected_rider
                        )

                    # -------------------------------------
                    # CREATE ORDER
                    # -------------------------------------

                    order = Order.objects.create(
                        customer=request.user,
                        vendor=vendor,
                        **order_data,
                        subtotal=order_subtotal,
                        delivery_fee=delivery_fee,
                        total_amount=order_total,
                    )

                    # -------------------------------------
                    # CREATE DELIVERY
                    # -------------------------------------

                    delivery_data = {
                        'order': order,
                        'rider': selected_rider,
                        'status': Delivery.Status.PENDING,
                        'recipient_name': order.recipient_name,
                        'delivery_phone': order.delivery_phone,
                        'delivery_address': order.delivery_address,
                        'delivery_town': order.delivery_town,
                    }

                    # Include GPS coordinates only if the
                    # Delivery model actually has those fields.
                    delivery_field_names = {
                        field.name
                        for field in Delivery._meta.concrete_fields
                    }

                    for coordinate_field in (
                        'delivery_latitude',
                        'delivery_longitude',
                    ):
                        if coordinate_field in delivery_field_names:
                            delivery_data[coordinate_field] = (
                                form.cleaned_data.get(coordinate_field)
                            )

                    delivery = Delivery(**delivery_data)

                    delivery.full_clean()
                    delivery.save()

                    # -------------------------------------
                    # CREATE ORDER ITEMS
                    # -------------------------------------

                    for product, quantity in items:

                        line_total = product.price * quantity

                        OrderItem.objects.create(
                            order=order,
                            product=product,
                            product_name=product.name,
                            unit_price=product.price,
                            quantity=quantity,
                            line_total=line_total,
                        )

                        # IMPORTANT:
                        # Do not deduct physical stock here.
                        #
                        # The OrderItem reserves the quantity.
                        # Stock is deducted only after successful
                        # delivery through Delivery.mark_as_delivered().

                    created_orders.append(order)

            # -------------------------------------------------
            # CHECKOUT TRANSACTION COMPLETED
            # -------------------------------------------------

            request.session[CART_SESSION_ID] = {}

            request.session['gaslink_success_order_ids'] = [
                order.id
                for order in created_orders
            ]

            request.session.modified = True

            messages.success(
                request,
                'Your order has been created successfully. '
                'Please complete your payment.'
            )

            if len(created_orders) == 1:
                return redirect(
                    'payments:pay',
                    order_id=created_orders[0].id,
                )

            return redirect('orders:success')

        except ValidationError as error:

            messages.error(
                request,
                ' '.join(error.messages)
            )

        except IntegrityError:
            logger.exception(
                'Database error occurred while creating checkout orders '
                'for customer %s.',
                request.user.pk,
            )

            messages.error(
                request,
                'We could not complete your order because of a database '
                'conflict. Please review your cart and try again.'
            )

    # -----------------------------------------------------
    # CHECKOUT PAGE
    # -----------------------------------------------------

    context = {
        'form': form,
        'cart_items': cart_items,
        'vendor_groups': vendor_groups,
        'subtotal': subtotal,
        'vendor_count': len(vendor_groups),
        'order_count': len(vendor_groups),
    }

    return render(
        request,
        'checkout.html',
        context,
    )


# =========================================================
# ORDER SUCCESS
# =========================================================

@login_required
def order_success(request):
    """Display orders created during the customer's latest checkout."""

    order_ids = request.session.get(
        'gaslink_success_order_ids',
        [],
    )

    if not isinstance(order_ids, (list, tuple)) or not order_ids:
        messages.info(
            request,
            'No recent order confirmation was found. '
            'You can view your previous orders below.'
        )

        return redirect('orders:order_list')

    retrieved_orders = Order.objects.filter(
        id__in=order_ids,
        customer=request.user,
    ).select_related(
        'vendor',
        'customer',
        'delivery',
        'delivery__rider',
    ).prefetch_related(
        'items',
    )

    orders_by_id = {
        order.id: order
        for order in retrieved_orders
    }

    orders = [
        orders_by_id[order_id]
        for order_id in order_ids
        if order_id in orders_by_id
    ]

    if not orders:
        messages.info(
            request,
            'Your recent orders could not be found. '
            'Please check your order history.'
        )

        return redirect('orders:order_list')

    context = {
        'orders': orders,
        'order_count': len(orders),
    }

    return render(
        request,
        'order_success.html',
        context,
    )


# =========================================================
# CUSTOMER ORDER HISTORY
# =========================================================

@login_required
def order_list(request):

    orders = Order.objects.filter(
        customer=request.user,
    ).select_related(
        'vendor',
        'delivery',
        'delivery__rider',
    ).prefetch_related(
        'items',
    )

    return render(
        request,
        'order_list.html',
        {
            'orders': orders,
        },
    )


# =========================================================
# CUSTOMER ORDER DETAIL
# =========================================================

@login_required
def order_detail(request, pk):

    order = get_object_or_404(
        Order.objects.select_related(
            'vendor',
            'customer',
            'delivery',
            'delivery__rider',
        ).prefetch_related(
            'items',
        ),
        pk=pk,
        customer=request.user,
    )

    context = {
        'order': order,
        'delivery': getattr(order, 'delivery', None),
    }

    return render(
        request,
        'order_detail.html',
        context,
    )


# =========================================================
# VENDOR ORDER HISTORY
# =========================================================

@login_required
def vendor_order_list(request):

    try:
        vendor = request.user.vendor

    except Vendor.DoesNotExist:
        raise Http404('Vendor profile not found.')

    if vendor.status != Vendor.Status.APPROVED:
        raise Http404(
            'Vendor account is not approved.'
        )

    orders = Order.objects.filter(
        vendor=vendor,
    ).select_related(
        'customer',
        'delivery',
        'delivery__rider',
    ).prefetch_related(
        'items',
    )

    context = {
        'orders': orders,
        'vendor_view': True,
    }

    return render(
        request,
        'order_list.html',
        context,
    )


# =========================================================
# VENDOR ORDER DETAIL
# =========================================================

@login_required
def vendor_order_detail(request, pk):

    try:
        vendor = request.user.vendor

    except Vendor.DoesNotExist:
        raise Http404('Vendor profile not found.')

    if vendor.status != Vendor.Status.APPROVED:
        raise Http404(
            'Vendor account is not approved.'
        )

    order = get_object_or_404(
        Order.objects.select_related(
            'vendor',
            'customer',
            'delivery',
            'delivery__rider',
        ).prefetch_related(
            'items',
        ),
        pk=pk,
        vendor=vendor,
    )

    context = {
        'order': order,
        'delivery': getattr(order, 'delivery', None),
        'vendor_view': True,
    }

    return render(
        request,
        'order_detail.html',
        context,
    )
