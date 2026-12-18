
from collections import defaultdict
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from products.models import Product
from vendors.models import Vendor

from .forms import CheckoutForm
from .models import Order, OrderItem


User = get_user_model()


# =========================================================
# CART CONFIGURATION
# =========================================================

CART_SESSION_ID = 'gaslink_cart'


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
        vendor__status=Vendor.Status.APPROVED
    ).select_related(
        'vendor',
        'category'
    )

    product_map = {
        product.id: product
        for product in products
    }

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

        line_total = product.price * quantity

        item = {
            'product': product,
            'quantity': quantity,
            'line_total': line_total,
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
        vendor__status=Vendor.Status.APPROVED
    )

    if product.stock_quantity < 1:

        messages.error(
            request,
            'This product is currently out of stock.'
        )

        return redirect(
            'products:detail',
            pk=product.pk
        )

    cart = get_cart(request)

    product_key = str(product.id)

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

    if new_quantity > product.stock_quantity:

        messages.error(
            request,
            f'Only {product.stock_quantity} units are currently available.'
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
        Product,
        pk=product_id,
        is_available=True,
        vendor__status=Vendor.Status.APPROVED
    )

    if quantity < 1:

        messages.error(
            request,
            'Quantity must be at least 1.'
        )

    elif quantity > product.stock_quantity:

        messages.error(
            request,
            f'Only {product.stock_quantity} units are available.'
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
            Order.DeliveryMethod.RIDER
        ),
    }

    order_field_names = {
        field.name
        for field in Order._meta.get_fields()
        if hasattr(field, 'name')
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

    # Convert vendor groups to a normal dictionary.
    vendor_groups = dict(vendor_groups)

    initial_data = {
        'recipient_name': (
            request.user.get_full_name()
            or request.user.username
        ),

        'delivery_phone': getattr(
            request.user,
            'phone_number',
            ''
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
            vendor_groups=vendor_groups
        )

    else:

        form = CheckoutForm(
            initial=initial_data,
            vendor_groups=vendor_groups
        )

    # -----------------------------------------------------
    # PROCESS CHECKOUT
    # -----------------------------------------------------

    if request.method == 'POST' and form.is_valid():

        created_orders = []

        try:

            # Import Delivery locally to avoid unnecessary
            # model-import dependencies during app loading.
            from deliveries.models import Delivery

            with transaction.atomic():

                # -----------------------------------------
                # LOCK PRODUCTS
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
                )

                locked_map = {
                    product.id: product
                    for product in locked_products
                }

                # -----------------------------------------
                # VALIDATE PRODUCTS AND STOCK
                # -----------------------------------------

                validated_items = []

                for cart_item in cart_items:

                    product_id = cart_item['product'].id
                    quantity = cart_item['quantity']

                    product = locked_map.get(product_id)

                    if not product:

                        raise ValidationError(
                            'One or more products no longer exist.'
                        )

                    if (
                        not product.is_available
                        or product.vendor.status != Vendor.Status.APPROVED
                    ):

                        raise ValidationError(
                            f'{product.name} is no longer available.'
                        )

                    if (
                        quantity < 1
                        or quantity > product.stock_quantity
                    ):

                        raise ValidationError(
                            f'Insufficient stock for {product.name}. '
                            f'Available quantity: {product.stock_quantity}.'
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
                # CREATE SEPARATE ORDER FOR EACH VENDOR
                # -----------------------------------------

                for vendor_id, items in grouped_items.items():

                    vendor = items[0][0].vendor

                    # Calculate this vendor's subtotal.
                    order_subtotal = sum(
                        (
                            product.price * quantity
                            for product, quantity in items
                        ),
                        Decimal('0.00')
                    )

                    delivery_fee = Decimal('0.00')

                    order_total = order_subtotal + delivery_fee

                    if order_total <= Decimal('0.00'):

                        raise ValidationError(
                            'The order total must be greater than zero.'
                        )

                    # -------------------------------------
                    # GET RIDER SELECTED FOR THIS VENDOR
                    # -------------------------------------

                    selected_rider = None

                    if delivery_method == 'RIDER':

                        selected_rider = get_selected_rider(
                            form,
                            vendor
                        )

                        if not selected_rider:

                            raise ValidationError(
                                f'Please select a delivery rider '
                                f'for {vendor.business_name}.'
                            )

                        # Confirm the rider is still active.
                        # This also protects against an account
                        # being deactivated after form validation.
                        if (
                            selected_rider.role != 'RIDER'
                            or not selected_rider.is_active
                        ):

                            raise ValidationError(
                                f'The selected rider for '
                                f'{vendor.business_name} is no longer available. '
                                f'Please select another rider.'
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

                    # The rider is stored now, but the delivery
                    # remains PENDING until successful payment.
                    #
                    # Delivery.assign_rider() will be called
                    # after payment confirmation.

                    delivery = Delivery(
                        order=order,

                        rider=selected_rider,

                        status=Delivery.Status.PENDING,

                        recipient_name=order.recipient_name,

                        delivery_phone=order.delivery_phone,

                        delivery_address=order.delivery_address,

                        delivery_town=order.delivery_town,

                        delivery_latitude=form.cleaned_data.get(
                            'delivery_latitude'
                        ),

                        delivery_longitude=form.cleaned_data.get(
                            'delivery_longitude'
                        ),
                    )

                    # Validate delivery data before saving.
                    delivery.full_clean()

                    delivery.save()

                    # -------------------------------------
                    # CREATE ORDER ITEMS AND UPDATE STOCK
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

                        product.stock_quantity -= quantity

                        if product.stock_quantity == 0:
                            product.is_available = False

                        product.save(
                            update_fields=[
                                'stock_quantity',
                                'is_available',
                                'updated_at',
                            ]
                        )

                    created_orders.append(order)

            # -------------------------------------------------
            # TRANSACTION COMPLETED SUCCESSFULLY
            # -------------------------------------------------

            # Clear the cart only after all vendor orders,
            # deliveries and order items have been saved.
            request.session[CART_SESSION_ID] = {}

            request.session[
                'gaslink_success_order_ids'
            ] = [
                order.id
                for order in created_orders
            ]

            request.session.modified = True

            messages.success(
                request,
                'Your order has been created successfully. '
                'Please complete your payment.'
            )

            # One vendor: proceed directly to payment.
            if len(created_orders) == 1:

                return redirect(
                    'payments:pay',
                    order_id=created_orders[0].id
                )

            # Multiple vendors: show all created orders.
            return redirect('orders:success')

        except ValidationError as error:

            messages.error(
                request,
                ' '.join(error.messages)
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
        context
    )


# =========================================================
# ORDER SUCCESS
# =========================================================

@login_required
def order_success(request):
    """Display orders created during the customer's latest checkout."""

    order_ids = request.session.get(
        'gaslink_success_order_ids',
        []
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
        customer=request.user
    ).select_related(
        'vendor',
        'customer',
        'delivery',
        'delivery__rider'
    ).prefetch_related(
        'items'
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
        context
    )


# =========================================================
# CUSTOMER ORDER HISTORY
# =========================================================

@login_required
def order_list(request):

    orders = Order.objects.filter(
        customer=request.user
    ).select_related(
        'vendor',
        'delivery',
        'delivery__rider'
    ).prefetch_related(
        'items'
    )

    return render(
        request,
        'order_list.html',
        {
            'orders': orders,
        }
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
            'delivery__rider'
        ).prefetch_related(
            'items'
        ),
        pk=pk,
        customer=request.user
    )

    context = {
        'order': order,
        'delivery': getattr(order, 'delivery', None),
    }

    return render(
        request,
        'order_detail.html',
        context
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
        vendor=vendor
    ).select_related(
        'customer',
        'delivery',
        'delivery__rider'
    ).prefetch_related(
        'items'
    )

    context = {
        'orders': orders,
        'vendor_view': True,
    }

    return render(
        request,
        'order_list.html',
        context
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
            'delivery__rider'
        ).prefetch_related(
            'items'
        ),
        pk=pk,
        vendor=vendor
    )

    context = {
        'order': order,
        'delivery': getattr(order, 'delivery', None),
        'vendor_view': True,
    }

    return render(
        request,
        'order_detail.html',
        context
    )
