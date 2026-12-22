
"""
GASLINK / FLAMORA AI Assistant - Secure Database Tools

Provides controlled, read-only access to GASLINK business information.

Supported authenticated roles:
    CUSTOMER
    VENDOR
    RIDER

Security principles:
    1. Every tool independently authenticates its caller.
    2. Every tool verifies the caller's actual Django role.
    3. Customers can only access their own orders.
    4. Vendors can only access their own business and orders.
    5. Riders can only access deliveries assigned to them.
    6. Only approved vendors with active owners are discoverable.
    7. This module never modifies orders, payments, stock or deliveries.
    8. The AI model never receives direct database access.
    9. User identity is supplied by Django, never by Gemini arguments.
   10. Vendor product setup lookups return database records by name,
       so vendors do not need to provide database IDs manually.

Business mutations belong in ai_assistant/actions/ and must use
existing application services and explicit user approval.
"""

from decimal import Decimal, InvalidOperation
from uuid import UUID

from django.apps import apps
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q

from accounts.models import User
from products.models import Product, ProductCategory
from vendors.models import Vendor
from orders.models import Order


# ============================================================
# CONFIGURATION
# ============================================================

DEFAULT_LIMIT = 10
MAX_LIMIT = 30
MAX_SEARCH_LENGTH = 150

CUSTOMER = User.Role.CUSTOMER
VENDOR_ROLE = User.Role.VENDOR
RIDER = User.Role.RIDER

PUBLIC_VENDOR_STATUS = Vendor.Status.APPROVED

SUPPORTED_ROLES = {
    CUSTOMER,
    VENDOR_ROLE,
    RIDER,
}


# ============================================================
# GENERIC SAFE ACCESS HELPERS
# ============================================================

def _safe_attr(instance, attribute, default=None):
    """Safely retrieve an optional model attribute or property."""
    try:
        value = getattr(instance, attribute, default)
    except (AttributeError, TypeError, ValueError):
        return default

    return default if value is None else value


def _display_value(instance, field_name, fallback=None):
    """Use Django's get_FIELD_display() where available."""
    display_method = getattr(
        instance,
        f"get_{field_name}_display",
        None,
    )

    if callable(display_method):
        try:
            return display_method()
        except (AttributeError, TypeError, ValueError):
            pass

    return _safe_attr(instance, field_name, fallback)


def _iso_datetime(value):
    """Convert date/time values to JSON-compatible ISO strings."""
    if value is None:
        return None

    if hasattr(value, "isoformat"):
        return value.isoformat()

    return str(value)


def _money(value):
    """Convert monetary values into JSON-compatible strings."""
    if value is None:
        return "0.00"

    try:
        return str(Decimal(str(value)))
    except (InvalidOperation, TypeError, ValueError):
        return "0.00"


def _success(data, message="Request completed successfully."):
    return {
        "success": True,
        "message": message,
        "data": data,
    }


# ============================================================
# SECURITY HELPERS
# ============================================================

def _require_active_user(user):
    """Require a real, authenticated and active Django user."""

    if user is None:
        raise PermissionDenied(
            "Authentication is required to use GASLINK AI tools."
        )

    if not getattr(user, "is_authenticated", False):
        raise PermissionDenied(
            "Please log in before using this GASLINK AI feature."
        )

    if not isinstance(user, User):
        raise PermissionDenied(
            "Invalid account supplied to GASLINK AI."
        )

    if not getattr(user, "is_active", False):
        raise PermissionDenied(
            "Your account is inactive. Please contact support."
        )

    return user


def _require_role(user, allowed_role):
    """Verify that an active user has the required role."""
    user = _require_active_user(user)

    if user.role != allowed_role:
        raise PermissionDenied(
            "You are not authorized to access this AI tool."
        )

    return user


def _require_customer(user):
    return _require_role(user, CUSTOMER)


def _require_vendor(user):
    """Require an active vendor account with an approved profile."""
    user = _require_role(user, VENDOR_ROLE)

    try:
        vendor = Vendor.objects.get(owner=user)
    except Vendor.DoesNotExist:
        raise PermissionDenied(
            "Your account does not have a registered vendor profile."
        )
    except Vendor.MultipleObjectsReturned:
        raise PermissionDenied(
            "Your account has an invalid vendor profile configuration."
        )

    if vendor.status != PUBLIC_VENDOR_STATUS:
        raise PermissionDenied(
            "Your vendor account is not approved for business operations."
        )

    return vendor


def _require_rider(user):
    return _require_role(user, RIDER)


# ============================================================
# INPUT VALIDATION
# ============================================================

def _clean_search_query(query, max_length=MAX_SEARCH_LENGTH):
    """Normalize and validate text search input."""

    if query is None:
        return ""

    if not isinstance(query, str):
        raise ValidationError("Search input must be text.")

    query = " ".join(query.split())

    if len(query) > max_length:
        raise ValidationError(
            f"Search input cannot exceed {max_length} characters."
        )

    return query


def _clean_limit(limit=DEFAULT_LIMIT):
    """Enforce a bounded result limit."""

    if isinstance(limit, bool):
        raise ValidationError("Invalid result limit.")

    if isinstance(limit, float):
        raise ValidationError(
            "Result limit must be a whole number."
        )

    try:
        cleaned = int(limit)
    except (TypeError, ValueError, OverflowError):
        raise ValidationError(
            "Result limit must be a valid integer."
        )

    if isinstance(limit, str) and str(cleaned) != limit.strip():
        raise ValidationError(
            "Result limit must be a whole number."
        )

    if cleaned < 1:
        raise ValidationError(
            "Result limit must be at least 1."
        )

    return min(cleaned, MAX_LIMIT)


def _clean_status(model, status):
    """Validate a status against the model's declared status choices."""

    if status in (None, ""):
        return None

    if not isinstance(status, str):
        raise ValidationError("Invalid status value.")

    status = status.strip().upper()

    try:
        status_field = model._meta.get_field("status")
    except Exception:
        raise ValidationError(
            "Status filtering is not available for this record."
        )

    valid_statuses = {
        str(value).upper()
        for value, _label in status_field.choices
    }

    if status not in valid_statuses:
        raise ValidationError(
            "The requested status is not supported."
        )

    return status


def _clean_uuid(value, field_name="identifier"):
    """Validate UUID-based identifiers."""

    if isinstance(value, bool):
        raise ValidationError(f"Invalid {field_name}.")

    try:
        return UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        raise ValidationError(f"Invalid {field_name}.")


def _clean_integer_id(value, field_name="identifier"):
    """Validate positive integer-based database identifiers."""

    if isinstance(value, bool) or isinstance(value, float):
        raise ValidationError(f"Invalid {field_name}.")

    try:
        cleaned = int(value)
    except (TypeError, ValueError, OverflowError):
        raise ValidationError(f"Invalid {field_name}.")

    if isinstance(value, str) and str(cleaned) != value.strip():
        raise ValidationError(f"Invalid {field_name}.")

    if cleaned <= 0:
        raise ValidationError(f"Invalid {field_name}.")

    return cleaned


def _clean_payment_status(status):
    """Validate payment status against the Order model's choices."""

    if status in (None, ""):
        return None

    if not isinstance(status, str):
        raise ValidationError("Invalid payment status.")

    status = status.strip().upper()

    try:
        choices = Order.PaymentStatus.choices
    except AttributeError:
        try:
            choices = Order._meta.get_field(
                "payment_status"
            ).choices
        except Exception:
            raise ValidationError(
                "Payment status filtering is unavailable."
            )

    valid_statuses = {
        str(value).upper()
        for value, _label in choices
    }

    if status not in valid_statuses:
        raise ValidationError(
            "Unsupported payment status."
        )

    return status


# ============================================================
# SERIALIZATION HELPERS
# ============================================================

def _serialize_product(product):
    """Serialize product information without exposing private account data."""

    category = _safe_attr(product, "category")
    vendor = _safe_attr(product, "vendor")
    stock_quantity = _safe_attr(product, "stock_quantity", 0)

    in_stock = _safe_attr(
        product,
        "in_stock",
        bool(stock_quantity and stock_quantity > 0),
    )

    return {
        "id": product.pk,
        "name": _safe_attr(product, "name", ""),
        "product_type": _display_value(
            product,
            "product_type",
            "",
        ),
        "product_type_code": _safe_attr(
            product,
            "product_type",
            "",
        ),
        "category": (
            _safe_attr(category, "name", "")
            if category else None
        ),
        "brand": _safe_attr(product, "brand", ""),
        "cylinder_size": (
            str(_safe_attr(product, "cylinder_size"))
            if _safe_attr(product, "cylinder_size") is not None
            else None
        ),
        "description": _safe_attr(
            product,
            "description",
            "",
        ),
        "price": _money(_safe_attr(product, "price")),
        "currency": "KES",
        "stock_quantity": stock_quantity,
        "is_available": bool(
            _safe_attr(product, "is_available", False)
        ),
        "in_stock": bool(in_stock),
        "vendor": (
            {
                "id": vendor.pk,
                "business_name": _safe_attr(
                    vendor,
                    "business_name",
                    "",
                ),
                "town": _safe_attr(vendor, "town", ""),
                "county": _safe_attr(vendor, "county", ""),
            }
            if vendor else None
        ),
        "created_at": _iso_datetime(
            _safe_attr(product, "created_at")
        ),
        "updated_at": _iso_datetime(
            _safe_attr(product, "updated_at")
        ),
    }


def _serialize_vendor(vendor):
    """
    Serialize public vendor information.

    This function must only be called with a vendor whose
    approved status and active owner have already been verified.
    """

    is_approved = _safe_attr(
        vendor,
        "is_approved",
        vendor.status == PUBLIC_VENDOR_STATUS,
    )

    return {
        "id": vendor.pk,
        "business_name": _safe_attr(
            vendor,
            "business_name",
            "",
        ),
        "description": _safe_attr(
            vendor,
            "description",
            "",
        ),
        "phone_number": _safe_attr(
            vendor,
            "phone_number",
            "",
        ),
        "email": _safe_attr(vendor, "email", ""),
        "website": _safe_attr(vendor, "website", ""),
        "address": _safe_attr(vendor, "address", ""),
        "landmark": _safe_attr(vendor, "landmark", ""),
        "town": _safe_attr(vendor, "town", ""),
        "county": _safe_attr(vendor, "county", ""),
        "latitude": (
            str(vendor.latitude)
            if _safe_attr(vendor, "latitude") is not None
            else None
        ),
        "longitude": (
            str(vendor.longitude)
            if _safe_attr(vendor, "longitude") is not None
            else None
        ),
        "google_maps_url": _safe_attr(
            vendor,
            "google_maps_url",
            "",
        ),
        "map_directions_url": _safe_attr(
            vendor,
            "map_directions_url",
            "",
        ),
        "business_hours": _safe_attr(
            vendor,
            "business_hours",
            "",
        ),
        "delivery_available": bool(
            _safe_attr(vendor, "delivery_available", False)
        ),
        "pickup_available": bool(
            _safe_attr(vendor, "pickup_available", False)
        ),
        "service_area": _safe_attr(
            vendor,
            "service_area",
            "",
        ),
        "is_approved": bool(is_approved),
    }


def _serialize_order_item(item):
    """Serialize one order item."""

    return {
        "product_id": _safe_attr(item, "product_id"),
        "product_name": _safe_attr(
            item,
            "product_name",
            "",
        ),
        "unit_price": _money(
            _safe_attr(item, "unit_price")
        ),
        "quantity": _safe_attr(item, "quantity", 0),
        "line_total": _money(
            _safe_attr(item, "line_total")
        ),
    }


def _serialize_order(order, include_customer=False):
    """
    Serialize an order.

    Customer delivery contact information is only included when
    the caller has passed the relevant ownership or vendor-role check.
    """

    vendor = _safe_attr(order, "vendor")

    data = {
        "id": order.pk,
        "order_number": str(
            _safe_attr(order, "order_number", order.pk)
        ),
        "status": _safe_attr(order, "status", ""),
        "status_display": _display_value(
            order,
            "status",
            "",
        ),
        "payment_status": _safe_attr(
            order,
            "payment_status",
            "",
        ),
        "payment_status_display": _display_value(
            order,
            "payment_status",
            "",
        ),
        "is_paid": bool(
            _safe_attr(order, "is_paid", False)
        ),
        "delivery_method": _display_value(
            order,
            "delivery_method",
            "",
        ),
        "subtotal": _money(
            _safe_attr(order, "subtotal")
        ),
        "delivery_fee": _money(
            _safe_attr(order, "delivery_fee")
        ),
        "total_amount": _money(
            _safe_attr(order, "total_amount")
        ),
        "currency": "KES",
        "vendor": (
            {
                "id": vendor.pk,
                "business_name": _safe_attr(
                    vendor,
                    "business_name",
                    "",
                ),
                "town": _safe_attr(
                    vendor,
                    "town",
                    "",
                ),
            }
            if vendor else None
        ),
        "items": [
            _serialize_order_item(item)
            for item in order.items.all()
        ],
        "created_at": _iso_datetime(
            _safe_attr(order, "created_at")
        ),
        "updated_at": _iso_datetime(
            _safe_attr(order, "updated_at")
        ),
    }

    if include_customer:
        data["customer"] = {
            "id": _safe_attr(order, "customer_id"),
            "name": _safe_attr(
                order,
                "recipient_name",
                "",
            ),
            "phone_number": _safe_attr(
                order,
                "delivery_phone",
                "",
            ),
        }

        data["delivery"] = {
            "recipient_name": _safe_attr(
                order,
                "recipient_name",
                "",
            ),
            "phone_number": _safe_attr(
                order,
                "delivery_phone",
                "",
            ),
            "address": _safe_attr(
                order,
                "delivery_address",
                "",
            ),
            "town": _safe_attr(
                order,
                "delivery_town",
                "",
            ),
            "notes": _safe_attr(
                order,
                "delivery_notes",
                "",
            ),
            "latitude": (
                str(order.delivery_latitude)
                if _safe_attr(order, "delivery_latitude") is not None
                else None
            ),
            "longitude": (
                str(order.delivery_longitude)
                if _safe_attr(order, "delivery_longitude") is not None
                else None
            ),
            "google_maps_url": _safe_attr(
                order,
                "google_maps_url",
                "",
            ),
        }

    return data


def _serialize_delivery(delivery):
    """
    Serialize an assigned rider delivery.

    Only the rider assigned to the delivery may receive this data.
    No delivery or order status is modified.
    """

    order = delivery.order

    return {
        "delivery_id": delivery.pk,
        "tracking_number": _safe_attr(
            delivery,
            "tracking_number",
            "",
        ),
        "delivery_status": _safe_attr(
            delivery,
            "status",
            "",
        ),
        "order": {
            "id": order.pk,
            "order_number": str(
                _safe_attr(order, "order_number", order.pk)
            ),
            "status": _safe_attr(order, "status", ""),
            "payment_status": _safe_attr(
                order,
                "payment_status",
                "",
            ),
            "is_paid": bool(
                _safe_attr(order, "is_paid", False)
            ),
            "total_amount": _money(
                _safe_attr(order, "total_amount")
            ),
            "currency": "KES",
            "recipient_name": _safe_attr(
                order,
                "recipient_name",
                "",
            ),
            "delivery_phone": _safe_attr(
                order,
                "delivery_phone",
                "",
            ),
            "delivery_address": _safe_attr(
                order,
                "delivery_address",
                "",
            ),
            "delivery_town": _safe_attr(
                order,
                "delivery_town",
                "",
            ),
            "delivery_notes": _safe_attr(
                order,
                "delivery_notes",
                "",
            ),
            "latitude": (
                str(order.delivery_latitude)
                if _safe_attr(order, "delivery_latitude") is not None
                else None
            ),
            "longitude": (
                str(order.delivery_longitude)
                if _safe_attr(order, "delivery_longitude") is not None
                else None
            ),
            "google_maps_url": _safe_attr(
                order,
                "google_maps_url",
                "",
            ),
            "delivery_method": _safe_attr(
                order,
                "delivery_method",
                "",
            ),
        },
    }


# ============================================================
# CUSTOMER PRODUCT TOOLS
# ============================================================

def search_products(
    user,
    query="",
    town="",
    category="",
    product_type="",
    limit=DEFAULT_LIMIT,
):
    """Search available products from approved vendors. CUSTOMER only."""

    _require_customer(user)

    query = _clean_search_query(query)
    town = _clean_search_query(town, 100)
    category = _clean_search_query(category, 100)
    product_type = _clean_search_query(
        product_type,
        30,
    ).upper()

    limit = _clean_limit(limit)

    products = Product.objects.filter(
        is_available=True,
        stock_quantity__gt=0,
        vendor__status=PUBLIC_VENDOR_STATUS,
        vendor__owner__is_active=True,
    ).select_related(
        "vendor",
        "category",
    )

    if query:
        products = products.filter(
            Q(name__icontains=query)
            | Q(brand__icontains=query)
            | Q(description__icontains=query)
            | Q(category__name__icontains=query)
            | Q(vendor__business_name__icontains=query)
        )

    if town:
        products = products.filter(
            vendor__town__icontains=town
        )

    if category:
        products = products.filter(
            category__name__icontains=category
        )

    if product_type:
        valid_types = {
            value
            for value, _label in Product.ProductType.choices
        }

        if product_type not in valid_types:
            raise ValidationError(
                "Unsupported product type."
            )

        products = products.filter(
            product_type=product_type
        )

    products = products.order_by(
        "-created_at",
        "-pk",
    )[:limit]

    results = [
        _serialize_product(product)
        for product in products
    ]

    return _success(
        {
            "count": len(results),
            "products": results,
        },
        "Available products retrieved successfully.",
    )


def get_product_details(user, product_id):
    """Retrieve details of an available product. CUSTOMER only."""

    _require_customer(user)

    product_id = _clean_integer_id(
        product_id,
        "product identifier",
    )

    try:
        product = Product.objects.select_related(
            "vendor",
            "category",
        ).get(
            pk=product_id,
            is_available=True,
            vendor__status=PUBLIC_VENDOR_STATUS,
            vendor__owner__is_active=True,
        )
    except Product.DoesNotExist:
        return _success(
            None,
            "This product is unavailable or could not be found.",
        )

    return _success(
        _serialize_product(product),
        "Product details retrieved successfully.",
    )


def list_product_categories(user):
    """List categories that currently have available products. CUSTOMER only."""

    _require_customer(user)

    available_category_ids = Product.objects.filter(
        is_available=True,
        stock_quantity__gt=0,
        vendor__status=PUBLIC_VENDOR_STATUS,
        vendor__owner__is_active=True,
    ).values_list(
        "category_id",
        flat=True,
    )

    categories = ProductCategory.objects.filter(
        pk__in=available_category_ids,
    ).order_by("name")

    results = [
        {
            "id": category.pk,
            "name": category.name,
            "description": _safe_attr(
                category,
                "description",
                "",
            ),
        }
        for category in categories
    ]

    return _success(
        {
            "count": len(results),
            "categories": results,
        },
        "Product categories retrieved successfully.",
    )


# ============================================================
# CUSTOMER VENDOR DISCOVERY TOOLS
# ============================================================

def search_vendors(
    user,
    query="",
    town="",
    limit=DEFAULT_LIMIT,
):
    """Find approved vendors. CUSTOMER only."""

    _require_customer(user)

    query = _clean_search_query(query)
    town = _clean_search_query(town, 100)
    limit = _clean_limit(limit)

    vendors = Vendor.objects.filter(
        status=PUBLIC_VENDOR_STATUS,
        owner__is_active=True,
    )

    if query:
        vendors = vendors.filter(
            Q(business_name__icontains=query)
            | Q(description__icontains=query)
            | Q(address__icontains=query)
            | Q(landmark__icontains=query)
            | Q(service_area__icontains=query)
            | Q(town__icontains=query)
            | Q(county__icontains=query)
        )

    if town:
        vendors = vendors.filter(
            town__icontains=town
        )

    vendors = vendors.order_by(
        "-created_at",
        "-pk",
    )[:limit]

    results = [
        _serialize_vendor(vendor)
        for vendor in vendors
    ]

    return _success(
        {
            "count": len(results),
            "vendors": results,
        },
        "Approved vendors retrieved successfully.",
    )


def get_vendor_details(user, vendor_id):
    """Retrieve public information about an approved vendor. CUSTOMER only."""

    _require_customer(user)

    vendor_id = _clean_integer_id(
        vendor_id,
        "vendor identifier",
    )

    try:
        vendor = Vendor.objects.get(
            pk=vendor_id,
            status=PUBLIC_VENDOR_STATUS,
            owner__is_active=True,
        )
    except Vendor.DoesNotExist:
        return _success(
            None,
            "This vendor is unavailable or could not be found.",
        )

    return _success(
        _serialize_vendor(vendor),
        "Vendor details retrieved successfully.",
    )


# ============================================================
# CUSTOMER ORDER TOOLS
# ============================================================

def get_customer_orders(
    user,
    status=None,
    limit=DEFAULT_LIMIT,
):
    """Retrieve orders belonging only to the authenticated customer."""

    user = _require_customer(user)

    status = _clean_status(Order, status)
    limit = _clean_limit(limit)

    orders = Order.objects.filter(
        customer=user,
    ).select_related(
        "vendor",
        "customer",
    ).prefetch_related(
        "items",
    )

    if status:
        orders = orders.filter(status=status)

    orders = orders.order_by(
        "-created_at",
        "-pk",
    )[:limit]

    results = [
        _serialize_order(order)
        for order in orders
    ]

    return _success(
        {
            "count": len(results),
            "orders": results,
        },
        "Your orders were retrieved successfully.",
    )


def get_customer_order_details(user, order_number):
    """Retrieve one order belonging to the authenticated customer."""

    user = _require_customer(user)

    order_number = _clean_uuid(
        order_number,
        "order number",
    )

    try:
        order = Order.objects.select_related(
            "vendor",
            "customer",
        ).prefetch_related(
            "items",
        ).get(
            order_number=order_number,
            customer=user,
        )
    except Order.DoesNotExist:
        return _success(
            None,
            "The requested order was not found in your account.",
        )

    return _success(
        _serialize_order(order),
        "Your order details were retrieved successfully.",
    )


# ============================================================
# VENDOR TOOLS
# ============================================================

def get_vendor_profile(user):
    """Retrieve the authenticated vendor's own approved business profile."""

    vendor = _require_vendor(user)

    return _success(
        _serialize_vendor(vendor),
        "Your vendor profile was retrieved successfully.",
    )


def get_vendor_products(
    user,
    query="",
    limit=DEFAULT_LIMIT,
):
    """Retrieve products belonging only to the authenticated vendor."""

    vendor = _require_vendor(user)

    query = _clean_search_query(query)
    limit = _clean_limit(limit)

    products = Product.objects.filter(
        vendor=vendor,
    ).select_related(
        "vendor",
        "category",
    )

    if query:
        products = products.filter(
            Q(name__icontains=query)
            | Q(brand__icontains=query)
            | Q(description__icontains=query)
            | Q(category__name__icontains=query)
        )

    products = products.order_by(
        "-created_at",
        "-pk",
    )[:limit]

    results = [
        _serialize_product(product)
        for product in products
    ]

    return _success(
        {
            "count": len(results),
            "products": results,
        },
        "Your business products were retrieved successfully.",
    )


def get_vendor_orders(
    user,
    status=None,
    payment_status=None,
    limit=DEFAULT_LIMIT,
):
    """
    Retrieve orders belonging only to the authenticated vendor.

    Customer delivery contact details are included because they
    are needed by the vendor to fulfil their own orders.
    """

    vendor = _require_vendor(user)

    status = _clean_status(Order, status)
    payment_status = _clean_payment_status(payment_status)
    limit = _clean_limit(limit)

    orders = Order.objects.filter(
        vendor=vendor,
    ).select_related(
        "vendor",
        "customer",
    ).prefetch_related(
        "items",
    )

    if status:
        orders = orders.filter(status=status)

    if payment_status:
        orders = orders.filter(
            payment_status=payment_status
        )

    orders = orders.order_by(
        "-created_at",
        "-pk",
    )[:limit]

    results = [
        _serialize_order(
            order,
            include_customer=True,
        )
        for order in orders
    ]

    return _success(
        {
            "count": len(results),
            "orders": results,
        },
        "Your business orders were retrieved successfully.",
    )


def get_vendor_order_details(user, order_number):
    """Retrieve an individual order belonging to the authenticated vendor."""

    vendor = _require_vendor(user)

    order_number = _clean_uuid(
        order_number,
        "order number",
    )

    try:
        order = Order.objects.select_related(
            "vendor",
            "customer",
        ).prefetch_related(
            "items",
        ).get(
            order_number=order_number,
            vendor=vendor,
        )
    except Order.DoesNotExist:
        return _success(
            None,
            "This order was not found in your business account.",
        )

    return _success(
        _serialize_order(
            order,
            include_customer=True,
        ),
        "Your order details were retrieved successfully.",
    )


# ============================================================
# VENDOR PRODUCT SETUP LOOKUP
# ============================================================

def get_vendor_product_setup_options(
    user,
    category_query="",
    rider_query="",
    limit=DEFAULT_LIMIT,
):
    """
    Find product categories and active riders for vendor product setup.

    VENDOR only.

    This is a READ-ONLY lookup tool. It allows the AI assistant
    to resolve names such as "Cylinder" or "Jaba" into real
    database records.

    The vendor does not need to know or provide database IDs.

    Important:
        - Only active rider accounts are returned.
        - This does not assign a rider to a vendor.
        - This does not create or modify a product.
        - Multiple matches are returned so the assistant can
          ask the vendor to distinguish between them.
        - The actual product creation action must validate the
          selected records again before saving.
    """

    _require_vendor(user)

    category_query = _clean_search_query(
        category_query,
        100,
    )

    rider_query = _clean_search_query(
        rider_query,
        100,
    )

    limit = _clean_limit(limit)

    # --------------------------------------------------------
    # PRODUCT CATEGORIES
    # --------------------------------------------------------

    categories = ProductCategory.objects.all()

    if category_query:
        categories = categories.filter(
            Q(name__icontains=category_query)
            | Q(description__icontains=category_query)
        )

    categories = categories.order_by("name", "pk")[:limit]

    category_results = [
        {
            "id": category.pk,
            "name": category.name,
            "description": _safe_attr(
                category,
                "description",
                "",
            ),
        }
        for category in categories
    ]

    # --------------------------------------------------------
    # ACTIVE RIDERS
    # --------------------------------------------------------

    riders = User.objects.filter(
        role=RIDER,
        is_active=True,
    )

    if rider_query:
        riders = riders.filter(
            Q(first_name__icontains=rider_query)
            | Q(last_name__icontains=rider_query)
            | Q(username__icontains=rider_query)
        )

    riders = riders.order_by(
        "first_name",
        "last_name",
        "username",
        "pk",
    )[:limit]

    rider_results = []

    for rider in riders:
        full_name = " ".join(
            part for part in [
                _safe_attr(rider, "first_name", ""),
                _safe_attr(rider, "last_name", ""),
            ]
            if part
        ).strip()

        rider_results.append({
            "id": rider.pk,
            "name": full_name or rider.username,
            "username": rider.username,
            "is_active": rider.is_active,
            "role": rider.role,
        })

    return _success(
        {
            "categories": {
                "count": len(category_results),
                "results": category_results,
                "search": category_query,
            },
            "active_riders": {
                "count": len(rider_results),
                "results": rider_results,
                "search": rider_query,
            },
            "lookup_notes": [
                "Category and rider IDs are internal database identifiers.",
                "The assistant should use the returned IDs internally.",
                "If multiple records match a requested name, ask the vendor to clarify.",
                "Only active accounts with the RIDER role are included.",
                "This lookup does not create a permanent vendor-to-rider assignment.",
                "The product creation handler must validate the selected records again.",
            ],
        },
        "Product categories and active riders retrieved successfully.",
    )


# ============================================================
# RIDER DELIVERY TOOLS
# ============================================================

def _get_delivery_model():
    """Resolve the Delivery model without importing it at module load time."""

    try:
        return apps.get_model(
            "deliveries",
            "Delivery",
        )
    except (LookupError, ValueError):
        raise ValidationError(
            "The delivery service is currently unavailable."
        )


def get_rider_deliveries(
    user,
    status=None,
    limit=DEFAULT_LIMIT,
):
    """Retrieve deliveries assigned to the authenticated rider."""

    user = _require_rider(user)

    Delivery = _get_delivery_model()

    status = _clean_status(Delivery, status)
    limit = _clean_limit(limit)

    deliveries = Delivery.objects.filter(
        rider=user,
    ).select_related(
        "order",
        "order__vendor",
        "order__customer",
    )

    if status:
        deliveries = deliveries.filter(status=status)

    deliveries = deliveries.order_by("-pk")[:limit]

    results = [
        _serialize_delivery(delivery)
        for delivery in deliveries
    ]

    return _success(
        {
            "count": len(results),
            "deliveries": results,
        },
        "Your assigned deliveries were retrieved successfully.",
    )


def get_rider_delivery_details(user, delivery_id):
    """Retrieve one delivery assigned to the authenticated rider."""

    user = _require_rider(user)

    delivery_id = _clean_integer_id(
        delivery_id,
        "delivery identifier",
    )

    Delivery = _get_delivery_model()

    try:
        delivery = Delivery.objects.select_related(
            "order",
            "order__vendor",
            "order__customer",
        ).get(
            pk=delivery_id,
            rider=user,
        )
    except Delivery.DoesNotExist:
        return _success(
            None,
            "This delivery was not found among your assignments.",
        )

    return _success(
        _serialize_delivery(delivery),
        "Delivery details retrieved successfully.",
    )


# ============================================================
# ROLE-BASED TOOL REGISTRY
# ============================================================

def get_tools_for_role(user):
    """
    Return read-only tools available to the authenticated user's role.

    The action registry is responsible for exposing the corresponding
    JSON function declarations to Gemini.

    Every function still performs its own security checks.
    """

    user = _require_active_user(user)

    if user.role == CUSTOMER:
        return {
            "search_products": search_products,
            "get_product_details": get_product_details,
            "list_product_categories": list_product_categories,
            "search_vendors": search_vendors,
            "get_vendor_details": get_vendor_details,
            "get_customer_orders": get_customer_orders,
            "get_customer_order_details": get_customer_order_details,
        }

    if user.role == VENDOR_ROLE:
        return {
            "get_vendor_profile": get_vendor_profile,
            "get_vendor_products": get_vendor_products,
            "get_vendor_orders": get_vendor_orders,
            "get_vendor_order_details": get_vendor_order_details,
            "get_vendor_product_setup_options": (
                get_vendor_product_setup_options
            ),
        }

    if user.role == RIDER:
        return {
            "get_rider_deliveries": get_rider_deliveries,
            "get_rider_delivery_details": get_rider_delivery_details,
        }

    raise PermissionDenied(
        "Your account role does not have access to GASLINK AI tools."
    )


def get_tool_names_for_role(user):
    """Return the names of tools available to the authenticated user."""

    return list(
        get_tools_for_role(user).keys()
    )


def get_tools_information():
    """Return general information about this module."""

    return {
        "module": "GASLINK AI Tools",
        "version": "2.1.0",
        "access_mode": "READ_ONLY",
        "supported_roles": [
            CUSTOMER,
            VENDOR_ROLE,
            RIDER,
        ],
        "can_modify_orders": False,
        "can_modify_payments": False,
        "can_modify_stock": False,
        "can_modify_products": False,
        "can_modify_vendors": False,
        "can_modify_deliveries": False,
        "can_assign_riders": False,
        "can_resolve_product_categories": True,
        "can_search_active_riders": True,
        "requires_authenticated_user": True,
    }
