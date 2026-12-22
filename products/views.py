
import logging

from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q, Count, Sum
from django.views.decorators.http import require_POST

from vendors.models import Vendor

from .models import Product, ProductCategory
from .forms import ProductForm


logger = logging.getLogger(__name__)


# =========================================================
# APPROVED VENDOR CHECK
# =========================================================

def get_approved_vendor(user):
    """
    Return the vendor account belonging to the logged-in user.

    Only active, approved vendors can manage products.
    """

    if not user or not user.is_authenticated:
        raise PermissionDenied(
            'You must be logged in to manage products.'
        )

    if not user.is_active:
        raise PermissionDenied(
            'Your account is not active.'
        )

    if getattr(user, 'role', None) != 'VENDOR':
        raise PermissionDenied(
            'Only vendor accounts can manage products.'
        )

    try:
        vendor = user.vendor

    except Vendor.DoesNotExist:
        raise PermissionDenied(
            'You must register as a vendor before managing products.'
        )

    if vendor.status != Vendor.Status.APPROVED:
        raise PermissionDenied(
            'Your vendor account must be approved before managing products.'
        )

    return vendor


# =========================================================
# AI PRODUCT CREATION SERVICE
# =========================================================

def create_product_for_vendor(vendor, product_data):
    """
    Create a product for an approved vendor.

    This function is designed to be called by the AI action
    execution handler AFTER the vendor explicitly approves
    the proposed product creation.

    Security:
    - Requires an actual approved Vendor instance.
    - Vendor ownership comes from the trusted application.
    - Vendor ownership cannot be supplied through product_data.
    - Uses ProductForm for the same validation as the dashboard.
    - Saves the product inside a database transaction.
    - Does not modify existing products.
    - Does not alter orders, payments or delivery workflows.

    Returns:
        Product: The newly created product.

    Raises:
        ValidationError: If the supplied product information is invalid.
        PermissionDenied: If the vendor is not approved.
    """

    if not isinstance(vendor, Vendor) or not vendor.pk:
        raise PermissionDenied(
            'A valid vendor account is required to create a product.'
        )

    if vendor.status != Vendor.Status.APPROVED:
        raise PermissionDenied(
            'Only approved vendors can publish products.'
        )

    if not isinstance(product_data, dict):
        raise ValidationError(
            'Product information must be supplied as a valid object.'
        )

    # Only accept fields that belong to ProductForm.
    # Vendor ownership is deliberately excluded.
    allowed_fields = {
        'name',
        'category',
        'product_type',
        'brand',
        'cylinder_size',
        'description',
        'price',
        'stock_quantity',
        'image',
        'preferred_rider',
        'is_available',
    }

    cleaned_input = {
        key: value
        for key, value in product_data.items()
        if key in allowed_fields
    }

    # Do not let an absent checkbox make a newly listed
    # product unavailable accidentally.
    if 'is_available' not in cleaned_input:
        cleaned_input['is_available'] = True

    with transaction.atomic():

        form = ProductForm(
            data=cleaned_input,
            vendor=vendor,
        )

        if not form.is_valid():

            logger.warning(
                'AI product creation validation failed for vendor %s: %s',
                vendor.pk,
                form.errors.as_json(),
            )

            raise ValidationError(
                form.errors
            )

        # ProductForm assigns the trusted vendor and performs
        # model validation before saving.
        product = form.save()

        logger.info(
            'Product %s created for vendor %s through an approved action.',
            product.pk,
            vendor.pk,
        )

        return product


# =========================================================
# STOCK RESERVATION HELPERS
# =========================================================

def get_reserved_quantity(product_id):
    """
    Calculate the quantity committed to unfinished orders.

    Reservations include:
    - Pending orders
    - Confirmed orders
    - Processing orders
    - Ready orders

    Reservations are released when:
    - An order is completed
    - An order is cancelled
    - Payment is failed or refunded
    - Delivery is failed or cancelled

    Physical stock is deducted only after successful delivery.
    """

    from orders.models import Order, OrderItem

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

    reserved_quantity = (
        OrderItem.objects
        .filter(
            product_id=product_id,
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
        .aggregate(
            total_reserved=Sum('quantity')
        )
    )

    return reserved_quantity['total_reserved'] or 0


# =========================================================
# PRODUCT LIST
# =========================================================

def product_list(request):
    """
    Display products belonging to approved vendors.

    Supports searching and category filtering.
    """

    products = Product.objects.filter(
        is_available=True,
        stock_quantity__gt=0,
        vendor__status=Vendor.Status.APPROVED,
    ).select_related(
        'vendor',
        'category',
        'preferred_rider',
    )

    search_query = request.GET.get(
        'search',
        ''
    ).strip()

    category_id = request.GET.get(
        'category',
        ''
    ).strip()

    if search_query:
        products = products.filter(
            Q(name__icontains=search_query)
            | Q(brand__icontains=search_query)
            | Q(description__icontains=search_query)
            | Q(vendor__business_name__icontains=search_query)
        )

    if category_id:
        products = products.filter(
            category_id=category_id
        )

    categories = ProductCategory.objects.all()

    context = {
        'products': products,
        'categories': categories,
        'search_query': search_query,
        'selected_category': category_id,
    }

    return render(
        request,
        'product_list.html',
        context,
    )


# =========================================================
# PRODUCT DETAILS
# =========================================================

def product_detail(request, pk):
    """
    Display details of an available product.
    """

    product = get_object_or_404(
        Product.objects.select_related(
            'vendor',
            'category',
            'preferred_rider',
        ),
        pk=pk,
        is_available=True,
        stock_quantity__gt=0,
        vendor__status=Vendor.Status.APPROVED,
    )

    related_products = Product.objects.filter(
        category=product.category,
        is_available=True,
        stock_quantity__gt=0,
        vendor__status=Vendor.Status.APPROVED,
    ).exclude(
        pk=product.pk
    ).select_related(
        'vendor',
        'category',
    )[:4]

    context = {
        'product': product,
        'related_products': related_products,
    }

    return render(
        request,
        'product_detail.html',
        context,
    )


# =========================================================
# CREATE PRODUCT
# =========================================================

@login_required
def product_create(request):
    """
    Allow an approved vendor to add a product.

    The vendor is automatically assigned from the logged-in account.
    """

    vendor = get_approved_vendor(request.user)

    if request.method == 'POST':

        form = ProductForm(
            request.POST,
            request.FILES,
            vendor=vendor,
        )

        if form.is_valid():

            try:
                with transaction.atomic():

                    product = form.save()

                messages.success(
                    request,
                    'Product added successfully!'
                )

                return redirect(
                    'products:detail',
                    pk=product.pk,
                )

            except ValidationError as exc:

                form.add_error(None, exc)

                logger.warning(
                    'Product creation failed for vendor %s: %s',
                    vendor.pk,
                    exc,
                )

            except Exception:

                logger.exception(
                    'Unexpected product creation error for vendor %s.',
                    vendor.pk,
                )

                messages.error(
                    request,
                    'An unexpected error occurred while adding the product.'
                )

    else:

        form = ProductForm(
            vendor=vendor,
        )

    context = {
        'form': form,
        'vendor': vendor,
    }

    return render(
        request,
        'product_create.html',
        context,
    )


# =========================================================
# EDIT PRODUCT
# =========================================================

@login_required
def product_edit(request, pk):
    """
    Allow an approved vendor to edit only their own products.

    Stock quantity is managed separately to protect customer
    reservations.
    """

    vendor = get_approved_vendor(request.user)

    with transaction.atomic():

        product = get_object_or_404(
            Product.objects.select_for_update().select_related(
                'vendor',
                'category',
                'preferred_rider',
            ),
            pk=pk,
            vendor=vendor,
        )

        if request.method == 'POST':

            form = ProductForm(
                request.POST,
                request.FILES,
                instance=product,
                vendor=vendor,
            )

            if form.is_valid():

                try:

                    updated_product = form.save(commit=False)

                    updated_product.vendor = vendor

                    # Stock must only be changed through
                    # the dedicated stock endpoint.
                    updated_product.stock_quantity = (
                        product.stock_quantity
                    )

                    updated_product.full_clean()

                    updated_product.save()

                    form.save_m2m()

                    messages.success(
                        request,
                        'Product updated successfully!'
                    )

                    return redirect(
                        'products:detail',
                        pk=updated_product.pk,
                    )

                except ValidationError as exc:

                    form.add_error(None, exc)

                    logger.warning(
                        'Product update validation failed for product %s: %s',
                        product.pk,
                        exc,
                    )

        else:

            form = ProductForm(
                instance=product,
                vendor=vendor,
            )

    context = {
        'form': form,
        'product': product,
        'vendor': vendor,
    }

    return render(
        request,
        'product_edit.html',
        context,
    )


# =========================================================
# UPDATE PRODUCT STOCK
# =========================================================

@login_required
@require_POST
def update_product_stock(request, pk):
    """
    Allow an approved vendor to update the stock quantity
    of their own product.

    Rules:
    - Zero stock is allowed.
    - Negative stock is rejected.
    - New stock cannot be lower than reserved stock.
    - Physical stock is not deducted at checkout.
    - Successful delivery handles stock deduction.
    """

    vendor = get_approved_vendor(request.user)

    stock_value = request.POST.get(
        'stock_quantity',
        ''
    ).strip()

    try:

        new_stock = int(stock_value)

        if new_stock < 0:
            raise ValueError

    except (TypeError, ValueError):

        messages.error(
            request,
            'Enter a valid stock quantity. Stock cannot be negative.'
        )

        return redirect('vendors:dashboard')

    with transaction.atomic():

        product = get_object_or_404(
            Product.objects.select_for_update(),
            pk=pk,
            vendor=vendor,
        )

        reserved_quantity = get_reserved_quantity(
            product.pk
        )

        if new_stock < reserved_quantity:

            messages.error(
                request,
                f'You cannot set stock for {product.name} to {new_stock}. '
                f'{reserved_quantity} units are already reserved by '
                'unfinished customer orders. Your stock must be at '
                f'least {reserved_quantity}.'
            )

            return redirect('vendors:dashboard')

        product.stock_quantity = new_stock

        product.save(
            update_fields=[
                'stock_quantity',
                'updated_at',
            ]
        )

    messages.success(
        request,
        f'Stock updated successfully. {product.name} now has '
        f'{new_stock} physical units, with {reserved_quantity} reserved.'
    )

    return redirect('vendors:dashboard')


# =========================================================
# REMOVE PRODUCT FROM SALE / RESTORE PRODUCT
# =========================================================

@login_required
@require_POST
def toggle_product_availability(request, pk):
    """
    Remove a product from sale or restore it.

    Removing a product:
    - Does not delete the product.
    - Preserves historical orders.
    - Does not deduct stock.

    Restoring requires positive physical stock.
    """

    vendor = get_approved_vendor(request.user)

    action = request.POST.get(
        'action',
        ''
    ).strip().lower()

    with transaction.atomic():

        product = get_object_or_404(
            Product.objects.select_for_update(),
            pk=pk,
            vendor=vendor,
        )

        if action == 'remove':

            if not product.is_available:

                messages.info(
                    request,
                    f'{product.name} is already removed from sale.'
                )

            else:

                product.is_available = False

                product.save(
                    update_fields=[
                        'is_available',
                        'updated_at',
                    ]
                )

                messages.success(
                    request,
                    f'{product.name} has been removed from sale.'
                )

        elif action == 'restore':

            if product.stock_quantity <= 0:

                messages.error(
                    request,
                    'You cannot restore this product because its stock '
                    'is zero. Update the stock quantity first.'
                )

            elif product.is_available:

                messages.info(
                    request,
                    f'{product.name} is already available for sale.'
                )

            else:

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

        else:

            messages.error(
                request,
                'Invalid product availability action.'
            )

    return redirect('vendors:dashboard')


# =========================================================
# PRODUCT CATEGORIES
# =========================================================

def categories_view(request):
    """
    Display categories and the number of available products
    belonging to approved vendors.
    """

    categories = ProductCategory.objects.annotate(
        product_count=Count(
            'products',
            filter=Q(
                products__is_available=True,
                products__stock_quantity__gt=0,
                products__vendor__status=Vendor.Status.APPROVED,
            ),
            distinct=True,
        )
    )

    return render(
        request,
        'categories.html',
        {
            'categories': categories,
        },
    )
