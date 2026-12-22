"""
GASLINK / FLAMORA AI Assistant
Centralised Permissions and Access Control

Supported AI agent types:
- GUEST
- CUSTOMER
- VENDOR
- RIDER

Security principles:
- Public AI access is available to guests.
- Inactive accounts are denied access.
- Authenticated users can access only their own conversations.
- Each authenticated agent is restricted to its intended role.
- Guest access is limited to public functionality.
- Business records must pass ownership checks.
- Access is denied by default.
- Role and agent comparisons are case-insensitive.
"""

from functools import wraps

from django.core.exceptions import PermissionDenied


# ============================================================
# AI AGENT TYPES AND SUPPORTED ROLES
# ============================================================

GUEST = "GUEST"
CUSTOMER = "CUSTOMER"
VENDOR = "VENDOR"
RIDER = "RIDER"

SUPPORTED_AI_ROLES = (
    CUSTOMER,
    VENDOR,
    RIDER,
)

SUPPORTED_AGENT_TYPES = (
    GUEST,
    CUSTOMER,
    VENDOR,
    RIDER,
)


# ============================================================
# NORMALISATION UTILITIES
# ============================================================

def normalise_role(role):
    """
    Convert a role or TextChoices value into a standard string.

    Returns:
        str | None
    """

    if role is None:
        return None

    role = getattr(role, "value", role)

    if not isinstance(role, str):
        return None

    role = role.strip().upper()

    return role or None


def normalise_agent_type(agent_type):
    """
    Normalise an AI agent type.

    Supports both lowercase and uppercase values.

    Examples:
        vendor -> VENDOR
        VENDOR -> VENDOR
        guest -> GUEST

    Returns:
        str | None
    """

    agent_type = normalise_role(agent_type)

    if agent_type not in SUPPORTED_AGENT_TYPES:
        return None

    return agent_type


# ============================================================
# USER AUTHENTICATION
# ============================================================

def is_authenticated_user(user):
    """
    Check whether a user is authenticated and active.

    Returns:
        bool
    """

    if user is None:
        return False

    if not getattr(user, "is_authenticated", False):
        return False

    if not getattr(user, "is_active", False):
        return False

    return True


def is_guest_user(user):
    """
    Check whether the current visitor is anonymous.

    Inactive authenticated accounts are NOT guests.
    """

    if user is None:
        return True

    return not getattr(user, "is_authenticated", False)


def require_authenticated_user(user):
    """
    Require an authenticated and active user.

    Raises:
        PermissionDenied
    """

    if not is_authenticated_user(user):
        raise PermissionDenied(
            "You must be logged in with an active account "
            "to perform this action."
        )

    return user


def require_guest_or_authenticated_user(user):
    """
    Allow anonymous guests or authenticated active users.

    Inactive authenticated accounts are denied.
    """

    if is_guest_user(user):
        return None

    return require_authenticated_user(user)


# ============================================================
# USER ROLE DETECTION
# ============================================================

def get_user_role(user):
    """
    Retrieve and normalise the user's role.

    Supports ordinary string roles and Django TextChoices.

    Returns:
        str | None
    """

    if user is None:
        return None

    return normalise_role(getattr(user, "role", None))


def user_has_role(user, allowed_roles):
    """
    Check whether an authenticated user has an allowed role.

    Args:
        user: Django user instance.
        allowed_roles: String or iterable of role names.

    Returns:
        bool
    """

    if not is_authenticated_user(user):
        return False

    if isinstance(allowed_roles, str):
        allowed_roles = (allowed_roles,)

    try:
        allowed_roles = {
            normalise_role(role)
            for role in allowed_roles
        }
    except (TypeError, ValueError):
        return False

    allowed_roles.discard(None)

    if not allowed_roles:
        return False

    return get_user_role(user) in allowed_roles


def require_role(user, allowed_roles):
    """
    Require an authenticated user to have an allowed role.

    Raises:
        PermissionDenied
    """

    require_authenticated_user(user)

    if not user_has_role(user, allowed_roles):
        raise PermissionDenied(
            "You do not have permission to perform this action."
        )

    return user


# ============================================================
# AI AGENT ACCESS
# ============================================================

def get_agent_type_for_user(user):
    """
    Determine which AI assistant a visitor can access.

    Returns:
        GUEST, CUSTOMER, VENDOR or RIDER.

    Raises:
        PermissionDenied for inactive or unsupported accounts.
    """

    if is_guest_user(user):
        return GUEST

    require_authenticated_user(user)

    role = get_user_role(user)

    if role not in SUPPORTED_AI_ROLES:
        raise PermissionDenied(
            "Your account does not have access to an AI assistant."
        )

    return role


def can_access_agent(user, agent_type):
    """
    Check whether a visitor can access a particular AI agent.

    GUEST:
        Anonymous visitors only.

    CUSTOMER, VENDOR, RIDER:
        Authenticated active users with the matching role.

    Returns:
        bool
    """

    agent_type = normalise_agent_type(agent_type)

    if agent_type is None:
        return False

    if agent_type == GUEST:
        return is_guest_user(user)

    if not is_authenticated_user(user):
        return False

    return get_user_role(user) == agent_type


def require_agent_access(user, agent_type):
    """
    Require access to a specific AI assistant.

    Agent types are normalised before checking permissions.
    This supports both uppercase and lowercase agent values.

    Raises:
        PermissionDenied
    """

    normalised_agent = normalise_agent_type(agent_type)

    if normalised_agent is None:
        raise PermissionDenied(
            "The requested AI assistant is not supported."
        )

    if not can_access_agent(user, normalised_agent):
        raise PermissionDenied(
            "You are not authorised to access this AI assistant."
        )

    if normalised_agent == GUEST:
        return None

    return require_authenticated_user(user)


def require_public_agent_access(user):
    """
    Allow guests and authenticated marketplace users to access
    the public-facing assistant.

    This does NOT grant access to private business records.
    """

    if is_guest_user(user):
        return None

    require_authenticated_user(user)

    if get_user_role(user) not in SUPPORTED_AI_ROLES:
        raise PermissionDenied(
            "Your account does not have access to the AI assistant."
        )

    return user


# ============================================================
# CONVERSATION ACCESS
# ============================================================

def can_access_conversation(user, conversation):
    """
    Check whether an authenticated user owns an AI conversation.

    The conversation must:
    - Belong to the authenticated user.
    - Have a supported agent type.
    - Match the user's actual account role.

    Agent types are normalised to support lowercase values
    stored by the conversation service.

    Guest conversation ownership is handled separately by
    the conversation service using its guest-session mechanism.

    Returns:
        bool
    """

    if not is_authenticated_user(user):
        return False

    if conversation is None:
        return False

    conversation_user_id = getattr(
        conversation,
        "user_id",
        None,
    )

    if conversation_user_id is None:
        return False

    if conversation_user_id != user.pk:
        return False

    conversation_agent = normalise_agent_type(
        getattr(conversation, "agent_type", None)
    )

    if conversation_agent not in SUPPORTED_AI_ROLES:
        return False

    return can_access_agent(
        user,
        conversation_agent,
    )


def require_conversation_access(user, conversation):
    """
    Require ownership and correct agent-role access.

    Raises:
        PermissionDenied
    """

    require_authenticated_user(user)

    if not can_access_conversation(user, conversation):
        raise PermissionDenied(
            "You are not authorised to access this conversation."
        )

    return conversation


# ============================================================
# BUSINESS OBJECT OWNERSHIP
# ============================================================

def can_access_owned_object(
    user,
    obj,
    owner_field="user",
    allowed_roles=None,
):
    """
    Check whether an authenticated user owns a business object.

    Examples:

        can_access_owned_object(
            user,
            vendor,
            owner_field="owner",
            allowed_roles=VENDOR,
        )

        can_access_owned_object(
            user,
            order,
            owner_field="customer",
            allowed_roles=CUSTOMER,
        )

    Guest users cannot access private business objects.

    Returns:
        bool
    """

    if not is_authenticated_user(user):
        return False

    if obj is None:
        return False

    if not isinstance(owner_field, str):
        return False

    owner_field = owner_field.strip()

    if not owner_field:
        return False

    if allowed_roles is not None:
        if not user_has_role(user, allowed_roles):
            return False

    owner_id_field = f"{owner_field}_id"

    owner_id = getattr(
        obj,
        owner_id_field,
        None,
    )

    if owner_id is not None:
        return owner_id == user.pk

    # Fallback for relationships without a direct *_id attribute.
    owner = getattr(
        obj,
        owner_field,
        None,
    )

    if owner is None:
        return False

    return getattr(owner, "pk", None) == user.pk


def require_owned_object(
    user,
    obj,
    owner_field="user",
    allowed_roles=None,
):
    """
    Require ownership of a business object.

    Raises:
        PermissionDenied
    """

    require_authenticated_user(user)

    if not can_access_owned_object(
        user=user,
        obj=obj,
        owner_field=owner_field,
        allowed_roles=allowed_roles,
    ):
        raise PermissionDenied(
            "You are not authorised to access this resource."
        )

    return obj


# ============================================================
# ROLE-BASED DJANGO VIEW DECORATOR
# ============================================================

def ai_role_required(*allowed_roles):
    """
    Restrict a Django view to authenticated users with
    the specified AI-supported roles.

    Example:

        @ai_role_required(VENDOR)
        def vendor_ai_dashboard(request):
            ...

    This decorator does not provide guest access.
    Use require_public_agent_access() for public endpoints.
    """

    normalised_roles = tuple(
        normalise_role(role)
        for role in allowed_roles
    )

    if not normalised_roles:
        raise ValueError(
            "At least one allowed role must be supplied."
        )

    if any(role is None for role in normalised_roles):
        raise ValueError(
            "Invalid or empty AI role supplied."
        )

    invalid_roles = (
        set(normalised_roles) - set(SUPPORTED_AI_ROLES)
    )

    if invalid_roles:
        raise ValueError(
            "Unsupported AI roles: "
            + ", ".join(sorted(invalid_roles))
        )

    def decorator(view_func):

        @wraps(view_func)
        def wrapper(request, *args, **kwargs):

            require_role(
                request.user,
                normalised_roles,
            )

            return view_func(
                request,
                *args,
                **kwargs,
            )

        return wrapper

    return decorator


# ============================================================
# PERMISSION DIAGNOSTICS
# ============================================================

def get_permission_summary(user):
    """
    Return a safe summary of the current user's AI permissions.

    This is useful for debugging and internal application logic.

    It does not expose private business records.
    """

    if is_guest_user(user):
        return {
            "authenticated": False,
            "active": False,
            "role": None,
            "agent_type": GUEST,
            "can_access_ai": True,
            "can_access_private_records": False,
            "can_propose_mutations": False,
        }

    if not is_authenticated_user(user):
        return {
            "authenticated": bool(
                getattr(user, "is_authenticated", False)
            ),
            "active": False,
            "role": get_user_role(user),
            "agent_type": None,
            "can_access_ai": False,
            "can_access_private_records": False,
            "can_propose_mutations": False,
        }

    role = get_user_role(user)

    supported = role in SUPPORTED_AI_ROLES

    return {
        "authenticated": True,
        "active": True,
        "role": role,
        "agent_type": role if supported else None,
        "can_access_ai": supported,
        "can_access_private_records": supported,
        "can_propose_mutations": role == VENDOR,
    }
