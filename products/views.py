
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Q, Count

from vendors.models import Vendor
from .models import Product, ProductCategory
from .forms import ProductForm


# --------------------------------------------------
# APPROVED VENDOR CHECK
# --------------------------------------------------

def get_approved_vendor(user):
    """
    Return the vendor account belonging to the logged-in user.
    Only approved vendors can manage products.
    """

    try:
        vendor = user.vendor
    except Vendor.DoesNotExist:
        raise PermissionDenied(
            "You must register as a vendor before managing products."
        )

    if vendor.status != Vendor.Status.APPROVED:
        raise PermissionDenied(
            "Your vendor account must be approved before managing products."
        )

    return vendor


# --------------------------------------------------
# PRODUCT LIST
# --------------------------------------------------

def product_list(request):
    """
    Display available products belonging to approved vendors.
    Supports searching and category filtering.
    """

    products = Product.objects.filter(
        is_available=True,
        stock_quantity__gt=0,
        vendor__status=Vendor.Status.APPROVED
    ).select_related(
        'vendor',
        'category',
        'preferred_rider'
    )

    search_query = request.GET.get('search', '').strip()
    category_id = request.GET.get('category', '').strip()

    if search_query:
        products = products.filter(
            Q(name__icontains=search_query) |
            Q(brand__icontains=search_query) |
            Q(description__icontains=search_query) |
            Q(vendor__business_name__icontains=search_query)
        )

    if category_id:
        products = products.filter(category_id=category_id)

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
        context
    )


# --------------------------------------------------
# PRODUCT DETAILS
# --------------------------------------------------

def product_detail(request, pk):
    """
    Display details of an available product.
    """

    product = get_object_or_404(
        Product.objects.select_related(
            'vendor',
            'category',
            'preferred_rider'
        ),
        pk=pk,
        is_available=True,
        stock_quantity__gt=0,
        vendor__status=Vendor.Status.APPROVED
    )

    related_products = Product.objects.filter(
        category=product.category,
        is_available=True,
        stock_quantity__gt=0,
        vendor__status=Vendor.Status.APPROVED
    ).exclude(
        pk=product.pk
    ).select_related(
        'vendor',
        'category'
    )[:4]

    context = {
        'product': product,
        'related_products': related_products,
    }

    return render(
        request,
        'product_detail.html',
        context
    )


# --------------------------------------------------
# CREATE PRODUCT
# --------------------------------------------------

@login_required
def product_create(request):
    """
    Allow an approved vendor to add a product.

    The vendor is assigned from the logged-in account.
    The vendor cannot be selected or changed through POST data.
    """

    vendor = get_approved_vendor(request.user)

    if request.method == 'POST':

        form = ProductForm(
            request.POST,
            request.FILES,
            vendor=vendor
        )

        if form.is_valid():

            product = form.save(commit=False)

            # Always associate the product with the logged-in vendor.
            product.vendor = vendor

            product.save()

            messages.success(
                request,
                'Product added successfully!'
            )

            return redirect(
                'products:detail',
                pk=product.pk
            )

    else:

        form = ProductForm(
            vendor=vendor
        )

    context = {
        'form': form,
        'vendor': vendor,
    }

    return render(
        request,
        'product_create.html',
        context
    )


# --------------------------------------------------
# EDIT PRODUCT
# --------------------------------------------------

@login_required
def product_edit(request, pk):
    """
    Allow an approved vendor to edit only their own products.
    """

    vendor = get_approved_vendor(request.user)

    product = get_object_or_404(
        Product.objects.select_related(
            'vendor',
            'category',
            'preferred_rider'
        ),
        pk=pk,
        vendor=vendor
    )

    if request.method == 'POST':

        form = ProductForm(
            request.POST,
            request.FILES,
            instance=product,
            vendor=vendor
        )

        if form.is_valid():

            updated_product = form.save(commit=False)

            # Prevent the product from being transferred to another vendor.
            updated_product.vendor = vendor

            updated_product.save()

            messages.success(
                request,
                'Product updated successfully!'
            )

            return redirect(
                'products:detail',
                pk=updated_product.pk
            )

    else:

        form = ProductForm(
            instance=product,
            vendor=vendor
        )

    context = {
        'form': form,
        'product': product,
        'vendor': vendor,
    }

    return render(
        request,
        'product_edit.html',
        context
    )


# --------------------------------------------------
# PRODUCT CATEGORIES
# --------------------------------------------------

def categories_view(request):
    """
    Display product categories and the number of available
    products belonging to approved vendors.
    """

    categories = ProductCategory.objects.annotate(
        product_count=Count(
            'products',
            filter=Q(
                products__is_available=True,
                products__stock_quantity__gt=0,
                products__vendor__status=Vendor.Status.APPROVED
            ),
            distinct=True
        )
    )

    return render(
        request,
        'categories.html',
        {
            'categories': categories
        }
    )
