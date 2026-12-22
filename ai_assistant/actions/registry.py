
"""
GASLINK / FLAMORA AI Assistant
Central Tool and Action Registry

Responsibilities:
- Register approved read-only tools and business mutations.
- Define Gemini-compatible function declarations.
- Restrict tools and mutations to authorized agent roles.
- Validate tool names, schemas and arguments.
- Execute registered read-only tools only.
- Provide trusted mutation handlers to executor.py.

Security:
- Gemini never receives Python handler references.
- Django injects the authenticated user into handlers.
- Guest users cannot access private tools or mutations.
- Unknown tools and unexpected arguments are rejected.
- Read-only tools cannot execute business mutations.
- Business mutations require explicit approval.
- Mutation execution is delegated to executor.py.
- Vendor ownership is derived from the authenticated account.
"""

import json
import math
from copy import deepcopy

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q

from ai_assistant.permissions import CUSTOMER, VENDOR, RIDER, GUEST
from ai_assistant.actions.validators import (
    validate_agent_access,
    validate_action_name,
    require_active_user,
)
from ai_assistant import tools as assistant_tools


# ==========================================================
# REGISTRY CONFIGURATION
# ==========================================================

READ_ONLY = "READ_ONLY"
MUTATION = "MUTATION"

SUPPORTED_ACCESS_MODES = frozenset({
    READ_ONLY,
    MUTATION,
})

SUPPORTED_AGENTS = frozenset({
    str(CUSTOMER).upper(),
    str(VENDOR).upper(),
    str(RIDER).upper(),
    str(GUEST).upper(),
})

PRIVATE_AGENTS = frozenset({
    str(CUSTOMER).upper(),
    str(VENDOR).upper(),
    str(RIDER).upper(),
})

MAX_TOOL_ARGUMENTS = 20_000
MAX_SCHEMA_DEPTH = 8
MAX_ARGUMENT_DEPTH = 8


# ==========================================================
# GENERAL HELPERS
# ==========================================================

def _normalise_agent(agent_type):
    if not isinstance(agent_type, str):
        raise PermissionDenied("Invalid AI assistant agent.")

    agent = agent_type.strip().upper()

    if agent not in SUPPORTED_AGENTS:
        raise PermissionDenied("Unsupported AI assistant agent.")

    return agent


def _normalise_allowed_agents(allowed_agents, action_name):
    if not isinstance(
        allowed_agents,
        (set, frozenset, tuple, list),
    ):
        raise ValidationError(
            f"Action '{action_name}' has invalid agent permissions."
        )

    agents = frozenset(
        _normalise_agent(agent)
        for agent in allowed_agents
    )

    if not agents:
        raise ValidationError(
            f"Action '{action_name}' must have at least one allowed agent."
        )

    return agents


def _validate_description(description, action_name):
    if not isinstance(description, str) or not description.strip():
        raise ValidationError(
            f"Action '{action_name}' requires a description."
        )

    return description.strip()


def _get_authenticated_role(user):
    if not user or not getattr(user, "is_authenticated", False):
        raise PermissionDenied(
            "You must be logged in to perform this action."
        )

    require_active_user(user)

    role = str(getattr(user, "role", "") or "").strip().upper()

    if role not in PRIVATE_AGENTS:
        raise PermissionDenied(
            "Your account does not have permission to use this action."
        )

    return role


def _validate_requested_agent(user, agent_type):
    actual_agent = _get_authenticated_role(user)
    requested_agent = _normalise_agent(agent_type)

    if requested_agent == GUEST:
        raise PermissionDenied(
            "Guest users cannot access private business tools."
        )

    if requested_agent != actual_agent:
        raise PermissionDenied(
            "Your AI assistant role does not match your logged-in account."
        )

    return actual_agent


def _require_approved_vendor(user):
    actual_agent = _get_authenticated_role(user)

    if actual_agent != str(VENDOR).upper():
        raise PermissionDenied(
            "Only authenticated vendors can manage marketplace products."
        )

    from vendors.models import Vendor

    try:
        vendor = Vendor.objects.select_related("owner").get(owner=user)
    except Vendor.DoesNotExist:
        raise PermissionDenied(
            "Your vendor profile could not be found."
        )

    if str(getattr(vendor, "status", "")).upper() != "APPROVED":
        raise PermissionDenied(
            "Your vendor account must be approved before adding products."
        )

    if not getattr(vendor.owner, "is_active", False):
        raise PermissionDenied("Your vendor account is inactive.")

    return vendor


# ==========================================================
# JSON SCHEMA BUILDERS
# ==========================================================

def _string(description, max_length=200, min_length=0, enum=None):
    schema = {
        "type": "string",
        "description": description,
        "maxLength": max_length,
        "minLength": min_length,
    }

    if enum is not None:
        schema["enum"] = list(enum)

    return schema


def _integer(description, minimum=1, maximum=50):
    return {
        "type": "integer",
        "description": description,
        "minimum": minimum,
        "maximum": maximum,
    }


def _number(description, minimum=None, maximum=None):
    schema = {
        "type": "number",
        "description": description,
    }

    if minimum is not None:
        schema["minimum"] = minimum

    if maximum is not None:
        schema["maximum"] = maximum

    return schema


def _boolean(description):
    return {
        "type": "boolean",
        "description": description,
    }


def _object_schema(properties=None, required=None):
    return {
        "type": "object",
        "properties": properties or {},
        "required": required or [],
        "additionalProperties": False,
    }


# ==========================================================
# JSON SCHEMA STRUCTURAL VALIDATION
# ==========================================================

def _validate_bounds(schema, action_name, kind):
    if kind == "string":
        minimum = schema.get("minLength")
        maximum = schema.get("maxLength")
        require_integer = True

    elif kind == "number":
        minimum = schema.get("minimum")
        maximum = schema.get("maximum")
        require_integer = False

    elif kind == "array":
        minimum = schema.get("minItems")
        maximum = schema.get("maxItems")
        require_integer = True

    else:
        return

    for value, label in (
        (minimum, "minimum"),
        (maximum, "maximum"),
    ):
        if value is None:
            continue

        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValidationError(
                f"Action '{action_name}' has an invalid {label} constraint."
            )

        if not math.isfinite(value) or value < 0:
            raise ValidationError(
                f"Action '{action_name}' has an invalid {label} constraint."
            )

        if require_integer and not isinstance(value, int):
            raise ValidationError(
                f"Action '{action_name}' requires an integer {label}."
            )

    if (
        minimum is not None
        and maximum is not None
        and minimum > maximum
    ):
        raise ValidationError(
            f"Action '{action_name}' has inconsistent schema bounds."
        )


def _validate_schema_definition(schema, action_name, depth=0):
    if depth > MAX_SCHEMA_DEPTH:
        raise ValidationError(
            f"Action '{action_name}' has an excessively nested schema."
        )

    if not isinstance(schema, dict):
        raise ValidationError(
            f"Action '{action_name}' has an invalid schema."
        )

    schema_type = schema.get("type")

    if schema_type == "object":
        properties = schema.get("properties", {})
        required = schema.get("required", [])

        if not isinstance(properties, dict) or not isinstance(required, list):
            raise ValidationError(
                f"Action '{action_name}' has invalid object properties."
            )

        if not all(
            isinstance(key, str) and key.strip()
            for key in properties
        ):
            raise ValidationError(
                f"Action '{action_name}' has invalid property names."
            )

        if not all(
            isinstance(field, str) and field.strip()
            for field in required
        ):
            raise ValidationError(
                f"Action '{action_name}' has invalid required fields."
            )

        if len(required) != len(set(required)):
            raise ValidationError(
                f"Action '{action_name}' has duplicate required fields."
            )

        if not set(required).issubset(properties):
            raise ValidationError(
                f"Action '{action_name}' requires an undefined field."
            )

        if schema.get("additionalProperties", False) is not False:
            raise ValidationError(
                f"Action '{action_name}' must reject additional properties."
            )

        for field_schema in properties.values():
            _validate_schema_definition(
                field_schema,
                action_name,
                depth + 1,
            )

    elif schema_type == "array":
        items = schema.get("items")

        if not isinstance(items, dict):
            raise ValidationError(
                f"Action '{action_name}' has an invalid array schema."
            )

        _validate_bounds(schema, action_name, "array")

        _validate_schema_definition(
            items,
            action_name,
            depth + 1,
        )

    elif schema_type == "string":
        _validate_bounds(schema, action_name, "string")

        enum = schema.get("enum")

        if enum is not None:
            if (
                not isinstance(enum, list)
                or not enum
                or not all(isinstance(value, str) for value in enum)
                or len(enum) != len(set(enum))
            ):
                raise ValidationError(
                    f"Action '{action_name}' has an invalid string enum."
                )

    elif schema_type in {"integer", "number"}:
        _validate_bounds(schema, action_name, "number")

    elif schema_type == "boolean":
        pass

    else:
        raise ValidationError(
            f"Action '{action_name}' uses an unsupported schema type."
        )

    return True


# ==========================================================
# REGISTRY ENTRY BUILDERS
# ==========================================================

def _register_read_tool(
    name,
    description,
    function,
    allowed_agents,
    parameters=None,
):
    name = validate_action_name(name)

    if not callable(function):
        raise ValidationError(
            f"Tool '{name}' must have a callable handler."
        )

    description = _validate_description(description, name)
    agents = _normalise_allowed_agents(allowed_agents, name)

    if GUEST in agents:
        raise ValidationError(
            "Private read-only tools cannot be assigned to guests."
        )

    schema = deepcopy(
        parameters if parameters is not None else _object_schema()
    )

    _validate_schema_definition(schema, name)

    if schema.get("type") != "object":
        raise ValidationError(
            f"Tool '{name}' must use an object parameter schema."
        )

    return {
        "name": name,
        "description": description,
        "parameters": schema,
        "handler": function,
        "function": function,
        "allowed_agents": agents,
        "access_mode": READ_ONLY,
        "requires_approval": False,
    }


def _register_mutation_action(
    name,
    description,
    function,
    allowed_agents,
    parameters,
):
    name = validate_action_name(name)

    if not callable(function):
        raise ValidationError(
            f"Mutation '{name}' must have a callable handler."
        )

    description = _validate_description(description, name)
    agents = _normalise_allowed_agents(allowed_agents, name)

    if GUEST in agents:
        raise ValidationError(
            "Guest users cannot be assigned business mutations."
        )

    schema = deepcopy(parameters)
    _validate_schema_definition(schema, name)

    if schema.get("type") != "object":
        raise ValidationError(
            f"Mutation '{name}' must use an object payload."
        )

    return {
        "name": name,
        "description": description,
        "parameters": schema,
        "handler": function,
        "function": function,
        "allowed_agents": agents,
        "access_mode": MUTATION,
        "requires_approval": True,
    }


# ==========================================================
# PRODUCT CATEGORY AND RIDER RESOLUTION
# ==========================================================

def _resolve_product_category(category_value):
    from products.models import ProductCategory

    if category_value is None:
        raise ValidationError("Please provide the product category.")

    value = str(category_value).strip()

    if not value:
        raise ValidationError("Please provide the product category.")

    try:
        category = ProductCategory.objects.filter(pk=value).first()
        if category:
            return category
    except (ValueError, TypeError, ValidationError):
        pass

    exact_matches = ProductCategory.objects.filter(
        name__iexact=value
    ).order_by("name")

    if exact_matches.count() == 1:
        return exact_matches.first()

    if exact_matches.count() > 1:
        raise ValidationError(
            f"More than one category matches '{value}'. "
            "Please specify the exact category name."
        )

    matches = ProductCategory.objects.filter(
        Q(name__icontains=value)
        | Q(description__icontains=value)
    ).order_by("name")

    count = matches.count()

    if count == 1:
        return matches.first()

    if count > 1:
        names = ", ".join(
            matches.values_list("name", flat=True)[:10]
        )
        raise ValidationError(
            f"The category '{value}' matches multiple categories: "
            f"{names}. Please specify which category you mean."
        )

    available = ", ".join(
        ProductCategory.objects.order_by("name").values_list(
            "name",
            flat=True,
        )[:20]
    )

    message = f"No product category named '{value}' was found."

    if available:
        message += f" Available categories: {available}."

    raise ValidationError(message)


def _rider_display_name(rider):
    return rider.get_full_name().strip() or rider.username


def _resolve_preferred_rider(rider_value):
    from accounts.models import User

    if rider_value is None:
        raise ValidationError("Please provide the preferred rider.")

    value = str(rider_value).strip()

    if not value:
        raise ValidationError("Please provide the preferred rider.")

    riders = User.objects.filter(
        role=User.Role.RIDER,
        is_active=True,
    )

    try:
        rider = riders.filter(pk=value).first()
        if rider:
            return rider
    except (ValueError, TypeError, ValidationError):
        pass

    name_parts = value.split()

    exact_query = Q(username__iexact=value)

    if len(name_parts) >= 2:
        exact_query |= Q(
            first_name__iexact=name_parts[0],
            last_name__iexact=" ".join(name_parts[1:]),
        )
    else:
        exact_query |= (
            Q(first_name__iexact=value)
            | Q(last_name__iexact=value)
        )

    exact_matches = riders.filter(exact_query).distinct()
    exact_count = exact_matches.count()

    if exact_count == 1:
        return exact_matches.first()

    if exact_count > 1:
        names = [
            f"{_rider_display_name(rider)} ({rider.username})"
            for rider in exact_matches[:10]
        ]
        raise ValidationError(
            f"More than one active rider matches '{value}': "
            f"{', '.join(names)}. Please specify the rider's full name."
        )

    partial_matches = riders.filter(
        Q(username__icontains=value)
        | Q(first_name__icontains=value)
        | Q(last_name__icontains=value)
    ).distinct()

    partial_count = partial_matches.count()

    if partial_count == 1:
        return partial_matches.first()

    if partial_count > 1:
        names = [
            f"{_rider_display_name(rider)} ({rider.username})"
            for rider in partial_matches[:10]
        ]
        raise ValidationError(
            f"Several active riders match '{value}': "
            f"{', '.join(names)}. Please specify the rider's full name."
        )

    available = [
        f"{_rider_display_name(rider)} ({rider.username})"
        for rider in riders.order_by(
            "first_name",
            "last_name",
            "username",
        )[:20]
    ]

    message = f"No active GASLINK rider named '{value}' was found."

    if available:
        message += " Available active riders: " + ", ".join(available) + "."
    else:
        message += " There are currently no active riders."

    raise ValidationError(message)


def _normalize_product_payload(product_data, user=None):
    """
    Normalize product data.

    The vendor identity is never accepted from the AI payload.
    Category and rider names are resolved to actual database records
    when an authenticated user is supplied.
    """
    if not isinstance(product_data, dict):
        raise ValidationError(
            "Product information must be supplied as an object."
        )

    payload = deepcopy(product_data)

    if not payload.get("category") and payload.get("category_name"):
        payload["category"] = payload["category_name"]

    if (
        not payload.get("preferred_rider")
        and payload.get("preferred_rider_name")
    ):
        payload["preferred_rider"] = payload["preferred_rider_name"]

    # Never accept ownership or account identity from Gemini.
    for field in (
        "vendor",
        "vendor_id",
        "owner",
        "owner_id",
        "user",
        "user_id",
    ):
        payload.pop(field, None)

    payload.pop("category_name", None)
    payload.pop("preferred_rider_name", None)

    if user is None:
        return payload

    _require_approved_vendor(user)

    category = _resolve_product_category(payload.get("category"))
    rider = _resolve_preferred_rider(payload.get("preferred_rider"))

    payload["category"] = str(category.pk)
    payload["preferred_rider"] = str(rider.pk)

    return payload


# ==========================================================
# TRUSTED BUSINESS MUTATION HANDLERS
# ==========================================================

def _create_product_for_authenticated_vendor(user, **product_data):
    """
    Trusted product creation handler.

    This handler is called by executor.py only after the approval
    workflow has confirmed the user's explicit approval.
    """
    require_active_user(user)

    vendor = _require_approved_vendor(user)

    if not isinstance(product_data, dict):
        raise ValidationError(
            "Product information must be supplied as an object."
        )

    normalized_data = _normalize_product_payload(
        product_data,
        user=user,
    )

    from products.views import create_product_for_vendor

    product = create_product_for_vendor(
        vendor=vendor,
        product_data=normalized_data,
    )

    return {
        "success": True,
        "product_id": str(product.pk),
        "name": product.name,
        "product_type": product.product_type,
        "category": (
            product.category.name
            if product.category_id
            else None
        ),
        "brand": product.brand or "",
        "price": str(product.price),
        "stock_quantity": product.stock_quantity,
        "preferred_rider": (
            _rider_display_name(product.preferred_rider)
            if product.preferred_rider_id
            else None
        ),
        "is_available": product.is_available,
        "vendor": vendor.business_name,
        "message": (
            f"Product '{product.name}' was created successfully."
        ),
    }


# ==========================================================
# TOOL AND MUTATION REGISTRY
# ==========================================================

TOOL_REGISTRY = {

    # ------------------------------------------------------
    # CUSTOMER PRODUCT DISCOVERY
    # ------------------------------------------------------

    "search_products": _register_read_tool(
        name="search_products",
        description=(
            "Search the GASLINK LPG marketplace for available products "
            "by product name, town, category or product type."
        ),
        function=assistant_tools.search_products,
        allowed_agents={CUSTOMER},
        parameters=_object_schema({
            "query": _string("Product name or search keywords.", 200),
            "town": _string("Town in which to search.", 100),
            "category": _string("Product category.", 100),
            "product_type": _string(
                "Product type: REFILL, EXCHANGE, CYLINDER or ACCESSORY.",
                50,
            ),
            "limit": _integer(
                "Maximum number of products to return.",
                1,
                20,
            ),
        }),
    ),

    "get_product_details": _register_read_tool(
        name="get_product_details",
        description="Retrieve detailed information about a marketplace product.",
        function=assistant_tools.get_product_details,
        allowed_agents={CUSTOMER},
        parameters=_object_schema(
            {
                "product_id": _string("UUID of the product.", 36, 1),
            },
            required=["product_id"],
        ),
    ),

    "list_product_categories": _register_read_tool(
        name="list_product_categories",
        description="List product categories available in the GASLINK marketplace.",
        function=assistant_tools.list_product_categories,
        allowed_agents={CUSTOMER},
    ),

    # ------------------------------------------------------
    # CUSTOMER VENDOR DISCOVERY
    # ------------------------------------------------------

    "search_vendors": _register_read_tool(
        name="search_vendors",
        description="Search approved GASLINK vendors by business name or town.",
        function=assistant_tools.search_vendors,
        allowed_agents={CUSTOMER},
        parameters=_object_schema({
            "query": _string("Vendor name or search keywords.", 200),
            "town": _string("Town in which to search.", 100),
            "limit": _integer("Maximum number of vendors to return.", 1, 20),
        }),
    ),

    "get_vendor_details": _register_read_tool(
        name="get_vendor_details",
        description="Retrieve public information about a specific GASLINK vendor.",
        function=assistant_tools.get_vendor_details,
        allowed_agents={CUSTOMER},
        parameters=_object_schema(
            {
                "vendor_id": _string("UUID of the vendor.", 36, 1),
            },
            required=["vendor_id"],
        ),
    ),

    # ------------------------------------------------------
    # CUSTOMER ORDER ENQUIRIES
    # ------------------------------------------------------

    "get_customer_orders": _register_read_tool(
        name="get_customer_orders",
        description="Retrieve orders belonging to the authenticated customer.",
        function=assistant_tools.get_customer_orders,
        allowed_agents={CUSTOMER},
        parameters=_object_schema({
            "status": _string("Optional order status filter.", 30),
            "limit": _integer("Maximum number of orders to return.", 1, 20),
        }),
    ),

    "get_customer_order_details": _register_read_tool(
        name="get_customer_order_details",
        description=(
            "Retrieve details of an order belonging to the authenticated customer."
        ),
        function=assistant_tools.get_customer_order_details,
        allowed_agents={CUSTOMER},
        parameters=_object_schema(
            {
                "order_number": _string("Order number or UUID.", 100, 1),
            },
            required=["order_number"],
        ),
    ),

    # ------------------------------------------------------
    # VENDOR BUSINESS ENQUIRIES
    # ------------------------------------------------------

    "get_vendor_profile": _register_read_tool(
        name="get_vendor_profile",
        description="Retrieve the authenticated vendor's own business profile.",
        function=assistant_tools.get_vendor_profile,
        allowed_agents={VENDOR},
    ),

    "get_vendor_products": _register_read_tool(
        name="get_vendor_products",
        description="Retrieve products belonging to the authenticated vendor.",
        function=assistant_tools.get_vendor_products,
        allowed_agents={VENDOR},
        parameters=_object_schema({
            "query": _string("Optional product search keywords.", 200),
            "limit": _integer("Maximum number of products to return.", 1, 20),
        }),
    ),

    "get_vendor_orders": _register_read_tool(
        name="get_vendor_orders",
        description="Retrieve incoming orders belonging to the authenticated vendor.",
        function=assistant_tools.get_vendor_orders,
        allowed_agents={VENDOR},
        parameters=_object_schema({
            "status": _string("Optional order status filter.", 30),
            "payment_status": _string("Optional payment status filter.", 30),
            "limit": _integer("Maximum number of orders to return.", 1, 20),
        }),
    ),

    "get_vendor_order_details": _register_read_tool(
        name="get_vendor_order_details",
        description=(
            "Retrieve details of an order belonging to the authenticated vendor."
        ),
        function=assistant_tools.get_vendor_order_details,
        allowed_agents={VENDOR},
        parameters=_object_schema(
            {
                "order_number": _string("Order number or UUID.", 100, 1),
            },
            required=["order_number"],
        ),
    ),

    "get_vendor_product_setup_options": _register_read_tool(
        name="get_vendor_product_setup_options",
        description=(
            "Search product categories and active GASLINK riders for the "
            "authenticated vendor when preparing a product. Use category_query "
            "to find a category by name and rider_query to find an active rider "
            "by name. This tool returns matching database records. Do not ask "
            "the vendor for database IDs when names can be looked up. If "
            "multiple riders match, ask the vendor to choose the correct rider."
        ),
        function=assistant_tools.get_vendor_product_setup_options,
        allowed_agents={VENDOR},
        parameters=_object_schema({
            "category_query": _string(
                "Category name or part of its name.",
                100,
            ),
            "rider_query": _string(
                "Rider's name, surname or username.",
                100,
            ),
            "limit": _integer(
                "Maximum number of matches to return.",
                1,
                20,
            ),
        }),
    ),

    # ------------------------------------------------------
    # RIDER DELIVERY ENQUIRIES
    # ------------------------------------------------------

    "get_rider_deliveries": _register_read_tool(
        name="get_rider_deliveries",
        description="Retrieve deliveries assigned to the authenticated rider.",
        function=assistant_tools.get_rider_deliveries,
        allowed_agents={RIDER},
        parameters=_object_schema({
            "status": _string("Optional delivery status filter.", 30),
            "limit": _integer("Maximum number of deliveries to return.", 1, 20),
        }),
    ),

    "get_rider_delivery_details": _register_read_tool(
        name="get_rider_delivery_details",
        description=(
            "Retrieve details about a delivery assigned to the authenticated rider."
        ),
        function=assistant_tools.get_rider_delivery_details,
        allowed_agents={RIDER},
        parameters=_object_schema(
            {
                "delivery_id": _string("UUID of the delivery.", 36, 1),
            },
            required=["delivery_id"],
        ),
    ),

    # ------------------------------------------------------
    # VENDOR BUSINESS MUTATION
    # ------------------------------------------------------

    "create_product": _register_mutation_action(
        name="create_product",
        description=(
            "Prepare a new LPG marketplace product for the authenticated "
            "approved vendor. Collect the product name, category name, "
            "product type, price, stock quantity, description and preferred "
            "active rider name. Do not ask the vendor for database IDs. "
            "Use get_vendor_product_setup_options to look up categories "
            "and active riders. Collect cylinder size when required by "
            "the product type. If stock is zero, the product must not be "
            "marked available. Summarize all product details and obtain "
            "the user's explicit approval before creating the product."
        ),
        function=_create_product_for_authenticated_vendor,
        allowed_agents={VENDOR},
        parameters=_object_schema(
            properties={
                "name": _string("Product name.", 200, 1),

                "category": _string(
                    "Product category name or database ID.",
                    100,
                ),

                "category_name": _string(
                    "Alternative field for the product category name.",
                    100,
                ),

                "product_type": _string(
                    "Product type.",
                    20,
                    1,
                    enum=[
                        "REFILL",
                        "EXCHANGE",
                        "CYLINDER",
                        "ACCESSORY",
                    ],
                ),

                "brand": _string(
                    "Product brand, if applicable.",
                    100,
                ),

                "cylinder_size": _number(
                    "Cylinder size in kilograms, when applicable.",
                    0.01,
                    1000,
                ),

                "description": _string(
                    "Description of the product.",
                    2000,
                ),

                "price": _number(
                    "Selling price in Kenyan shillings. Must be greater than zero.",
                    0.01,
                    10000000,
                ),

                "stock_quantity": _integer(
                    "Available stock quantity.",
                    0,
                    1000000,
                ),

                "preferred_rider": _string(
                    "Preferred active rider's name, username or database ID.",
                    100,
                ),

                "preferred_rider_name": _string(
                    "Alternative field for the preferred rider's name.",
                    100,
                ),

                "is_available": _boolean(
                    "Whether the product should be available to customers."
                ),
            },
            required=[
                "name",
                "product_type",
                "price",
                "stock_quantity",
            ],
        ),
    ),
}


# ==========================================================
# REGISTRY STRUCTURAL VALIDATION
# ==========================================================

def validate_registry():
    if not isinstance(TOOL_REGISTRY, dict):
        raise ValidationError(
            "The tool registry must be a dictionary."
        )

    for registry_name, tool in TOOL_REGISTRY.items():
        if not isinstance(tool, dict):
            raise ValidationError(
                f"Registry entry '{registry_name}' is invalid."
            )

        name = validate_action_name(tool.get("name", ""))

        if name != registry_name:
            raise ValidationError(
                f"Registry key and tool name do not match: {registry_name}."
            )

        if tool.get("access_mode") not in SUPPORTED_ACCESS_MODES:
            raise ValidationError(
                f"Tool '{name}' has an unsupported access mode."
            )

        handler = tool.get("handler")

        if (
            not callable(handler)
            or handler is not tool.get("function")
        ):
            raise ValidationError(
                f"Tool '{name}' has inconsistent handler references."
            )

        _validate_description(tool.get("description"), name)

        agents = tool.get("allowed_agents")

        if not isinstance(agents, frozenset) or not agents:
            raise ValidationError(
                f"Tool '{name}' has invalid allowed_agents."
            )

        if not agents.issubset(SUPPORTED_AGENTS):
            raise ValidationError(
                f"Tool '{name}' contains an unsupported agent."
            )

        if tool["access_mode"] == READ_ONLY:
            if tool.get("requires_approval") is not False:
                raise ValidationError(
                    f"Read-only tool '{name}' cannot require mutation approval."
                )

            if GUEST in agents:
                raise ValidationError(
                    f"Private read-only tool '{name}' cannot expose data to guests."
                )

        elif tool["access_mode"] == MUTATION:
            if tool.get("requires_approval") is not True:
                raise ValidationError(
                    f"Mutation '{name}' must require explicit approval."
                )

            if GUEST in agents:
                raise ValidationError(
                    f"Mutation '{name}' cannot be assigned to guests."
                )

        _validate_schema_definition(
            tool.get("parameters"),
            name,
        )

    read_only_count = sum(
        1
        for item in TOOL_REGISTRY.values()
        if item["access_mode"] == READ_ONLY
    )

    mutation_count = sum(
        1
        for item in TOOL_REGISTRY.values()
        if item["access_mode"] == MUTATION
    )

    return {
        "valid": True,
        "count": len(TOOL_REGISTRY),
        "read_only_count": read_only_count,
        "mutation_count": mutation_count,
    }


# ==========================================================
# ROLE-BASED TOOL ACCESS
# ==========================================================

def get_tools_for_agent(agent_type, user):
    agent_type = _normalise_agent(agent_type)

    if agent_type == GUEST:
        return []

    actual_agent = _validate_requested_agent(
        user=user,
        agent_type=agent_type,
    )

    validate_agent_access(
        user=user,
        agent_type=actual_agent,
    )

    return [
        tool
        for tool in TOOL_REGISTRY.values()
        if actual_agent in tool["allowed_agents"]
    ]


def get_tool_names_for_agent(agent_type, user):
    return [
        tool["name"]
        for tool in get_tools_for_agent(agent_type, user)
    ]


# ==========================================================
# GEMINI FUNCTION DECLARATIONS
# ==========================================================

def get_function_declarations(
    agent_type,
    user,
    include_mutations=False,
):
    available_tools = get_tools_for_agent(
        agent_type=agent_type,
        user=user,
    )

    declarations = []

    for tool in available_tools:
        access_mode = tool.get("access_mode")

        if access_mode == READ_ONLY:
            pass

        elif access_mode == MUTATION:
            if not include_mutations:
                continue

            if tool.get("requires_approval") is not True:
                raise PermissionDenied(
                    "An exposed mutation must require explicit approval."
                )

        else:
            raise PermissionDenied(
                "An unsupported tool access mode was encountered."
            )

        # Only Gemini-compatible declarations are returned.
        # Python handler references are deliberately excluded.
        declarations.append({
            "name": tool["name"],
            "description": tool["description"],
            "parameters": deepcopy(tool["parameters"]),
        })

    return declarations


# ==========================================================
# TOOL LOOKUP
# ==========================================================

def get_tool_definition(action_name, agent_type, user):
    action_name = validate_action_name(action_name)

    available_tools = get_tools_for_agent(
        agent_type=agent_type,
        user=user,
    )

    for tool in available_tools:
        if tool["name"] == action_name:
            if tool["access_mode"] != READ_ONLY:
                raise PermissionDenied(
                    "Business mutations cannot be executed as read-only tools."
                )

            return tool

    raise PermissionDenied(
        "This tool is not available to your AI assistant."
    )


def get_registered_action_definition(action_name):
    action_name = validate_action_name(action_name)

    entry = TOOL_REGISTRY.get(action_name)

    if entry is None:
        raise ValidationError(
            f"Action '{action_name}' is not registered."
        )

    return entry


# ==========================================================
# ARGUMENT VALIDATION
# ==========================================================

def _validate_argument_value(value, schema, field_name, depth=0):
    if depth > MAX_ARGUMENT_DEPTH:
        raise ValidationError(
            f"Argument '{field_name}' is too deeply nested."
        )

    expected_type = schema.get("type")

    if expected_type == "string":
        if not isinstance(value, str):
            raise ValidationError(
                f"Argument '{field_name}' must be text."
            )

        if len(value) > schema.get("maxLength", 10000):
            raise ValidationError(
                f"Argument '{field_name}' is too long."
            )

        if len(value) < schema.get("minLength", 0):
            raise ValidationError(
                f"Argument '{field_name}' is too short."
            )

        if value != value.strip():
            raise ValidationError(
                f"Argument '{field_name}' cannot contain leading or trailing whitespace."
            )

        allowed_values = schema.get("enum")

        if allowed_values is not None and value not in allowed_values:
            raise ValidationError(
                f"Argument '{field_name}' has an unsupported value."
            )

    elif expected_type == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValidationError(
                f"Argument '{field_name}' must be an integer."
            )

        if (
            schema.get("minimum") is not None
            and value < schema["minimum"]
        ):
            raise ValidationError(
                f"Argument '{field_name}' is below the allowed minimum."
            )

        if (
            schema.get("maximum") is not None
            and value > schema["maximum"]
        ):
            raise ValidationError(
                f"Argument '{field_name}' exceeds the allowed maximum."
            )

    elif expected_type == "number":
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise ValidationError(
                f"Argument '{field_name}' must be a finite number."
            )

        if (
            schema.get("minimum") is not None
            and value < schema["minimum"]
        ):
            raise ValidationError(
                f"Argument '{field_name}' is below the allowed minimum."
            )

        if (
            schema.get("maximum") is not None
            and value > schema["maximum"]
        ):
            raise ValidationError(
                f"Argument '{field_name}' exceeds the allowed maximum."
            )

    elif expected_type == "boolean":
        if not isinstance(value, bool):
            raise ValidationError(
                f"Argument '{field_name}' must be true or false."
            )

    elif expected_type == "object":
        if not isinstance(value, dict):
            raise ValidationError(
                f"Argument '{field_name}' must be an object."
            )

        _validate_object_arguments(
            value,
            schema,
            field_name,
            depth + 1,
        )

    elif expected_type == "array":
        if not isinstance(value, list):
            raise ValidationError(
                f"Argument '{field_name}' must be a list."
            )

        maximum_items = schema.get("maxItems", 200)
        minimum_items = schema.get("minItems", 0)

        if (
            len(value) > maximum_items
            or len(value) < minimum_items
        ):
            raise ValidationError(
                f"Argument '{field_name}' has an invalid number of items."
            )

        item_schema = schema.get("items")

        if not isinstance(item_schema, dict):
            raise ValidationError(
                f"Argument '{field_name}' has an invalid item schema."
            )

        for index, item in enumerate(value):
            _validate_argument_value(
                item,
                item_schema,
                f"{field_name}[{index}]",
                depth + 1,
            )

    else:
        raise ValidationError(
            f"Unsupported schema type for argument '{field_name}'."
        )


def _validate_object_arguments(arguments, schema, label, depth=0):
    if not isinstance(arguments, dict):
        raise ValidationError(
            f"{label} must be an object."
        )

    properties = schema.get("properties", {})
    required = schema.get("required", [])

    if schema.get("additionalProperties", False) is False:
        unexpected = set(arguments.keys()) - set(properties.keys())

        if unexpected:
            raise ValidationError(
                "Unexpected arguments: "
                + ", ".join(sorted(str(item) for item in unexpected))
            )

    missing = [
        field
        for field in required
        if field not in arguments
    ]

    if missing:
        raise ValidationError(
            "Missing required arguments: " + ", ".join(missing)
        )

    for field_name, value in arguments.items():
        field_schema = properties.get(field_name)

        if field_schema is None:
            continue

        _validate_argument_value(
            value=value,
            schema=field_schema,
            field_name=field_name,
            depth=depth + 1,
        )


def validate_tool_arguments(tool, arguments):
    if not isinstance(tool, dict):
        raise ValidationError("Invalid tool definition.")

    schema = tool.get("parameters")

    if not isinstance(schema, dict):
        raise ValidationError(
            "The tool has an invalid parameter schema."
        )

    if not isinstance(arguments, dict):
        raise ValidationError(
            "Tool arguments must be a JSON object."
        )

    try:
        serialized = json.dumps(
            arguments,
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError):
        raise ValidationError(
            "Tool arguments contain unsupported data."
        )

    if len(serialized.encode("utf-8")) > MAX_TOOL_ARGUMENTS:
        raise ValidationError(
            "Tool arguments exceed the permitted size."
        )

    _validate_object_arguments(
        arguments=arguments,
        schema=schema,
        label="Tool arguments",
    )

    return arguments


# ==========================================================
# READ-ONLY TOOL EXECUTION
# ==========================================================

def execute_registered_tool(
    action_name,
    arguments,
    user,
    agent_type,
):
    require_active_user(user)

    tool = get_tool_definition(
        action_name=action_name,
        agent_type=agent_type,
        user=user,
    )

    if tool.get("access_mode") != READ_ONLY:
        raise PermissionDenied(
            "Business mutations cannot be executed through "
            "the read-only tool registry."
        )

    if tool.get("requires_approval") is not False:
        raise PermissionDenied(
            "This operation must use the action approval workflow."
        )

    validated_arguments = validate_tool_arguments(
        tool=tool,
        arguments=arguments,
    )

    handler = tool.get("handler")

    if not callable(handler):
        raise ValidationError(
            "The registered tool has no executable handler."
        )

    # The authenticated Django user is injected by the server.
    result = handler(user, **validated_arguments)

    return {
        "success": True,
        "tool_name": tool["name"],
        "access_mode": READ_ONLY,
        "data": result,
    }


# ==========================================================
# REGISTRY INFORMATION
# ==========================================================

def get_registry_information(agent_type, user):
    available_tools = get_tools_for_agent(
        agent_type=agent_type,
        user=user,
    )

    return [
        {
            "name": tool["name"],
            "description": tool["description"],
            "access_mode": tool["access_mode"],
            "requires_approval": tool["requires_approval"],
        }
        for tool in available_tools
    ]


# ==========================================================
# MUTATION REGISTRY SUPPORT
# ==========================================================

def get_mutation_definition(action_name, user, agent_type):
    """
    Return a trusted mutation definition after independently validating
    the authenticated user's actual role and permissions.

    This function does not execute the mutation and does not bypass
    the explicit approval workflow.
    """
    action_name = validate_action_name(action_name)
    agent_type = _normalise_agent(agent_type)

    entry = TOOL_REGISTRY.get(action_name)

    if entry is None:
        raise ValidationError(
            f"Action '{action_name}' is not registered."
        )

    if entry.get("access_mode") != MUTATION:
        raise PermissionDenied(
            "This registry entry is not a business mutation."
        )

    if entry.get("requires_approval") is not True:
        raise PermissionDenied(
            "This mutation is not configured for explicit approval."
        )

    actual_agent = _validate_requested_agent(
        user=user,
        agent_type=agent_type,
    )

    allowed_agents = entry.get("allowed_agents", ())

    if actual_agent not in allowed_agents:
        raise PermissionDenied(
            "You are not authorised to perform this action."
        )

    if action_name == "create_product":
        _require_approved_vendor(user)

    handler = entry.get("handler")

    if not callable(handler):
        raise ValidationError(
            "The registered mutation has no trusted business handler."
        )

    _validate_schema_definition(
        entry.get("parameters"),
        action_name,
    )

    return entry


def validate_mutation_arguments(
    action_name,
    arguments,
    user=None,
):
    """
    Validate mutation arguments without executing the mutation.

    For create_product:
    - Category and rider names are accepted.
    - Category and rider database IDs can be resolved internally.
    - Vendor ownership is never accepted from the AI payload.
    - An authenticated vendor is checked when user is supplied.
    - Actual product creation remains the responsibility of executor.py.
    """
    action_name = validate_action_name(action_name)

    entry = get_registered_action_definition(action_name)

    if entry.get("access_mode") != MUTATION:
        raise PermissionDenied(
            "This action is not a registered mutation."
        )

    if entry.get("requires_approval") is not True:
        raise PermissionDenied(
            "This mutation does not require the configured approval workflow."
        )

    validated_arguments = validate_tool_arguments(
        tool=entry,
        arguments=arguments,
    )

    if action_name == "create_product":
        category_value = (
            validated_arguments.get("category")
            or validated_arguments.get("category_name")
        )

        rider_value = (
            validated_arguments.get("preferred_rider")
            or validated_arguments.get("preferred_rider_name")
        )

        if not category_value:
            raise ValidationError(
                "Please specify the product category."
            )

        if not rider_value:
            raise ValidationError(
                "Please specify the preferred rider."
            )

        if user is not None:
            _require_approved_vendor(user)

        return _normalize_product_payload(
            validated_arguments,
            user=user,
        )

    return validated_arguments
