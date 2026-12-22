
"""
GASLINK / FLAMORA AI Assistant
Central Action Validation Layer

Responsibilities:
- Validate authenticated users and their roles.
- Enforce guest restrictions.
- Validate AI agent access.
- Validate conversation ownership.
- Validate AssistantAction ownership.
- Validate action names, descriptions and payloads.
- Enforce action status and expiry rules.
- Prevent AI-generated payloads from controlling server identities.
- Provide shared validation functions for approvals.py,
  registry.py, executor.py and views.py.

Security:
- Gemini cannot choose the authenticated user.
- Gemini cannot override customer, vendor or rider ownership.
- Guest users cannot create or execute business actions.
- Proposed actions require explicit user confirmation.
- Authorization is checked again before execution.
- These validators never execute business operations.
"""

import json
import math
import re

from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone

from ai_assistant.models import AssistantAction, Conversation

# ============================================================
# CONSTANTS
# ============================================================

GUEST = "GUEST"
CUSTOMER = "CUSTOMER"
VENDOR = "VENDOR"
RIDER = "RIDER"

SUPPORTED_AGENT_TYPES = frozenset({
    GUEST,
    CUSTOMER,
    VENDOR,
    RIDER,
})

SUPPORTED_BUSINESS_ROLES = frozenset({
    CUSTOMER,
    VENDOR,
    RIDER,
})

MAX_ACTION_NAME_LENGTH = 100
MAX_ACTION_DESCRIPTION_LENGTH = 2000
MAX_PAYLOAD_BYTES = 20000
MAX_PAYLOAD_DEPTH = 8
MAX_PAYLOAD_ITEMS = 200
MAX_PAYLOAD_STRING_LENGTH = 5000
MAX_PAYLOAD_KEY_LENGTH = 100

ACTION_NAME_PATTERN = re.compile(
    r"^[a-z][a-z0-9_]{1,99}$"
)

GUEST_SESSION_HASH_PATTERN = re.compile(
    r"^[a-fA-F0-9]{64}$"
)

# Fields that must always be controlled by Django.
# These are checked recursively throughout action payloads.
SERVER_CONTROLLED_KEYS = frozenset({
    "user",
    "user_id",
    "authenticated_user",
    "authenticated_user_id",
    "owner",
    "owner_id",
    "owner_user",
    "owner_user_id",
    "actor",
    "actor_id",
    "customer",
    "customer_id",
    "vendor",
    "vendor_id",
    "vendor_user",
    "vendor_user_id",
    "rider",
    "rider_id",
    "rider_user",
    "rider_user_id",
    "created_by",
    "created_by_id",
    "updated_by",
    "updated_by_id",
    "requested_by",
    "requested_by_id",
    "is_staff",
    "is_superuser",
})

PENDING_ACTION_STATUSES = frozenset({
    AssistantAction.Status.PROPOSED,
    AssistantAction.Status.CONFIRMED,
})

FINAL_ACTION_STATUSES = frozenset({
    AssistantAction.Status.REJECTED,
    AssistantAction.Status.EXECUTED,
    AssistantAction.Status.FAILED,
    AssistantAction.Status.EXPIRED,
})

# ============================================================
# BASIC USER VALIDATION
# ============================================================

def has_authenticated_identity(user):
    """
    Check whether Django considers the requester authenticated.

    An inactive authenticated account is not treated as a guest.
    """

    return bool(
        user is not None
        and getattr(user, "is_authenticated", False)
    )

def is_authenticated(user):
    """
    Return True only for an authenticated, active account.
    """

    return bool(
        has_authenticated_identity(user)
        and getattr(user, "is_active", False)
    )

def is_guest(user):
    """
    A guest is an anonymous requester.

    Inactive authenticated accounts are not guests.
    """

    return not has_authenticated_identity(user)

def require_active_user(user):
    """
    Require an authenticated and active Django user.
    """

    if not has_authenticated_identity(user):
        raise PermissionDenied(
            "An authenticated account is required."
        )

    if not getattr(user, "is_active", False):
        raise PermissionDenied(
            "Your account is inactive. "
            "You cannot perform this operation."
        )

    return user

def require_guest(user):
    """
    Require a genuinely anonymous requester.
    """

    if has_authenticated_identity(user):
        raise PermissionDenied(
            "Authenticated accounts cannot use guest-only operations."
        )

    return True

def require_guest_or_authenticated_user(user):
    """
    Allow a genuine guest or an active authenticated account.
    """

    if has_authenticated_identity(user):
        require_active_user(user)

    return True

def get_user_role(user):
    """
    Return the normalized role of an active authenticated user.

    Only CUSTOMER, VENDOR and RIDER can use private business tools.
    """

    require_active_user(user)

    role = getattr(user, "role", None)

    if not role:
        raise PermissionDenied(
            "Your account does not have an assigned role."
        )

    normalized_role = str(role).strip().upper()

    if normalized_role not in SUPPORTED_BUSINESS_ROLES:
        raise PermissionDenied(
            "Your account role is not supported by the AI assistant."
        )

    return normalized_role

def require_user_role(user, expected_role):
    """
    Require the authenticated user to have a specific business role.
    """

    if not isinstance(expected_role, str):
        raise ValidationError(
            "Invalid expected user role."
        )

    expected_role = expected_role.strip().upper()

    if expected_role not in SUPPORTED_BUSINESS_ROLES:
        raise ValidationError(
            "Unsupported user role."
        )

    actual_role = get_user_role(user)

    if actual_role != expected_role:
        raise PermissionDenied(
            "You are not authorized to perform this operation."
        )

    return user

# ============================================================
# AGENT VALIDATION
# ============================================================

def validate_agent_type(agent_type):
    """
    Validate and normalize an AI agent type.
    """

    if not isinstance(agent_type, str):
        raise ValidationError(
            "Agent type must be a string."
        )

    normalized = agent_type.strip().upper()

    if normalized not in SUPPORTED_AGENT_TYPES:
        raise ValidationError(
            "Unsupported AI agent type."
        )

    return normalized

def validate_agent_access(user, agent_type):
    """
    Ensure the requested AI agent matches the requester.

    GUEST:
        Only anonymous requesters.

    CUSTOMER, VENDOR, RIDER:
        Only active authenticated users with the matching role.
    """

    agent_type = validate_agent_type(agent_type)

    if agent_type == GUEST:
        require_guest(user)
        return GUEST

    require_user_role(
        user=user,
        expected_role=agent_type,
    )

    return agent_type

def validate_registered_action_role(
    user,
    agent_type,
    allowed_agents,
):
    """
    Validate access to a registered tool or mutation.

    Supports:
    - set
    - frozenset
    - list
    - tuple

    This is important because registry entries use frozenset.
    """

    agent_type = validate_agent_access(
        user=user,
        agent_type=agent_type,
    )

    if not isinstance(
        allowed_agents,
        (set, frozenset, list, tuple),
    ):
        raise ValidationError(
            "Registered action has an invalid agent allowlist."
        )

    if not allowed_agents:
        raise ValidationError(
            "Registered action has no authorized agents."
        )

    normalized_agents = set()

    for agent in allowed_agents:
        normalized_agents.add(
            validate_agent_type(agent)
        )

    if agent_type not in normalized_agents:
        raise PermissionDenied(
            "This action is not available to your AI assistant."
        )

    return agent_type

# ============================================================
# GUEST SESSION VALIDATION
# ============================================================

def validate_guest_session_hash(guest_session_hash):
    """
    Validate the server-generated guest session hash.
    """

    if not isinstance(guest_session_hash, str):
        raise PermissionDenied(
            "A valid guest session is required."
        )

    guest_session_hash = guest_session_hash.strip()

    if not GUEST_SESSION_HASH_PATTERN.fullmatch(
        guest_session_hash
    ):
        raise PermissionDenied(
            "Invalid guest session."
        )

    return guest_session_hash

# ============================================================
# CONVERSATION OWNERSHIP
# ============================================================

def validate_conversation_ownership(
    conversation,
    user,
    guest_session_hash=None,
):
    """
    Verify that a conversation belongs to the requester.

    Authenticated users:
        Must own the conversation through conversation.user.

    Guests:
        Must own the conversation through the server-generated
        guest session hash.

    Authenticated users cannot access guest conversations.
    Guests cannot access authenticated conversations.
    """

    if not isinstance(conversation, Conversation):
        raise ValidationError(
            "A valid conversation is required."
        )

    # Authenticated conversation.
    if conversation.user_id is not None:

        require_active_user(user)

        if conversation.user_id != user.pk:
            raise PermissionDenied(
                "You cannot access another user's conversation."
            )

        expected_role = get_user_role(user)

        conversation_role = str(
            conversation.agent_type
        ).strip().upper()

        if conversation_role != expected_role:
            raise PermissionDenied(
                "This conversation does not belong to your AI role."
            )

        return conversation

    # Guest conversation.
    if conversation.guest_session_hash is not None:

        require_guest(user)

        guest_session_hash = validate_guest_session_hash(
            guest_session_hash
        )

        if conversation.guest_session_hash != guest_session_hash:
            raise PermissionDenied(
                "You cannot access another guest's conversation."
            )

        if str(conversation.agent_type).strip().upper() != GUEST:
            raise PermissionDenied(
                "Invalid guest conversation."
            )

        return conversation

    raise PermissionDenied(
        "This conversation has no valid owner."
    )

# ============================================================
# ACTION NAME AND DESCRIPTION VALIDATION
# ============================================================

def validate_action_name(action_name):
    """
    Validate an internal action identifier.

    Examples:
        create_product
        update_product
        place_order
        update_delivery_status
    """

    if not isinstance(action_name, str):
        raise ValidationError(
            "Action name must be a string."
        )

    action_name = action_name.strip()

    if len(action_name) > MAX_ACTION_NAME_LENGTH:
        raise ValidationError(
            "Action name is too long."
        )

    if not ACTION_NAME_PATTERN.fullmatch(action_name):
        raise ValidationError(
            "Invalid action name."
        )

    return action_name

def validate_action_description(description):
    """
    Validate a human-readable action description.
    """

    if not isinstance(description, str):
        raise ValidationError(
            "Action description must be text."
        )

    description = description.strip()

    if not description:
        raise ValidationError(
            "Action description cannot be empty."
        )

    if len(description) > MAX_ACTION_DESCRIPTION_LENGTH:
        raise ValidationError(
            "Action description is too long."
        )

    return description

# ============================================================
# PAYLOAD VALIDATION
# ============================================================

def _validate_payload_value(
    value,
    depth=0,
    counter=None,
):
    """
    Recursively validate JSON-compatible payload values.

    Rejects:
    - Unsupported Python objects.
    - Excessive nesting.
    - Excessive number of values.
    - Oversized strings.
    - Non-finite floating-point numbers.
    - Server-controlled identity fields.
    """

    if counter is None:
        counter = {"items": 0}

    if depth > MAX_PAYLOAD_DEPTH:
        raise ValidationError(
            "Action payload is too deeply nested."
        )

    counter["items"] += 1

    if counter["items"] > MAX_PAYLOAD_ITEMS:
        raise ValidationError(
            "Action payload contains too many values."
        )

    if value is None or isinstance(value, bool):
        return

    if isinstance(value, str):

        if len(value) > MAX_PAYLOAD_STRING_LENGTH:
            raise ValidationError(
                "An action payload value is too long."
            )

        return

    if isinstance(value, int):
        return

    if isinstance(value, float):

        if not math.isfinite(value):
            raise ValidationError(
                "Invalid numeric value in action payload."
            )

        return

    if isinstance(value, list):

        for item in value:
            _validate_payload_value(
                item,
                depth=depth + 1,
                counter=counter,
            )

        return

    if isinstance(value, dict):

        for key, item in value.items():

            if not isinstance(key, str):
                raise ValidationError(
                    "Action payload keys must be strings."
                )

            if not key.strip():
                raise ValidationError(
                    "Action payload contains an empty field name."
                )

            if len(key) > MAX_PAYLOAD_KEY_LENGTH:
                raise ValidationError(
                    "An action payload field name is too long."
                )

            normalized_key = key.strip().lower()

            if normalized_key in SERVER_CONTROLLED_KEYS:
                raise ValidationError(
                    f"The payload field '{key}' is controlled by the server."
                )

            _validate_payload_value(
                item,
                depth=depth + 1,
                counter=counter,
            )

        return

    raise ValidationError(
        "Action payload contains an unsupported data type."
    )

def validate_action_payload(payload):
    """
    Validate a structured JSON action payload.

    This performs structural and security validation only.

    Registry handlers must additionally validate:
    - Required business fields.
    - Product categories.
    - Prices and quantities.
    - Foreign-key references.
    - Business ownership.
    - Application-specific business rules.
    """

    if not isinstance(payload, dict):
        raise ValidationError(
            "Action payload must be a dictionary."
        )

    _validate_payload_value(payload)

    try:
        serialized = json.dumps(
            payload,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )

    except (TypeError, ValueError) as exc:
        raise ValidationError(
            "Action payload must contain valid JSON data."
        ) from exc

    payload_size = len(
        serialized.encode("utf-8")
    )

    if payload_size > MAX_PAYLOAD_BYTES:
        raise ValidationError(
            "Action payload exceeds the allowed size."
        )

    return payload

# ============================================================
# ACTION OWNERSHIP
# ============================================================

def validate_action_ownership(action, user):
    """
    Ensure an AssistantAction belongs to the authenticated user.

    Guest conversations cannot own executable business actions.
    """

    if not isinstance(action, AssistantAction):
        raise ValidationError(
            "A valid assistant action is required."
        )

    require_active_user(user)

    conversation = action.conversation

    if conversation is None or conversation.user_id is None:
        raise PermissionDenied(
            "Guest conversations cannot execute business actions."
        )

    if conversation.user_id != user.pk:
        raise PermissionDenied(
            "You cannot access another user's proposed action."
        )

    expected_role = get_user_role(user)

    conversation_role = str(
        conversation.agent_type
    ).strip().upper()

    if conversation_role != expected_role:
        raise PermissionDenied(
            "This action does not belong to your assistant role."
        )

    return action

# ============================================================
# ACTION STATUS VALIDATION
# ============================================================

def validate_action_status(action, required_status):
    """
    Ensure an action has the required status.
    """

    if not isinstance(action, AssistantAction):
        raise ValidationError(
            "A valid assistant action is required."
        )

    valid_statuses = {
        value
        for value, _label in AssistantAction.Status.choices
    }

    if required_status not in valid_statuses:
        raise ValidationError(
            "Invalid required action status."
        )

    if action.status != required_status:
        raise ValidationError(
            "This action is not in the required state."
        )

    return action

# ============================================================
# ACTION EXPIRY VALIDATION
# ============================================================

def validate_action_expiry(
    action,
    mark_expired=True,
):
    """
    Check whether an action has expired.

    Overdue PROPOSED or CONFIRMED actions are optionally
    persisted as EXPIRED.

    Raises ValidationError when expired.
    """

    if not isinstance(action, AssistantAction):
        raise ValidationError(
            "A valid assistant action is required."
        )

    now = timezone.now()

    if action.expires_at is None:
        return action

    if action.expires_at > now:
        return action

    if (
        mark_expired
        and action.status in PENDING_ACTION_STATUSES
    ):

        updated = AssistantAction.objects.filter(
            pk=action.pk,
            status__in=PENDING_ACTION_STATUSES,
            expires_at__lte=now,
        ).update(
            status=AssistantAction.Status.EXPIRED,
            updated_at=now,
        )

        if updated:
            action.status = AssistantAction.Status.EXPIRED

    raise ValidationError(
        "This proposed action has expired. "
        "Please request a new proposal."
    )

def expire_overdue_action(action):
    """
    Persist expiry for an overdue proposed or confirmed action.

    Returns:
        True if the database record was changed to EXPIRED.
        False if no expiry update was necessary.
    """

    if not isinstance(action, AssistantAction):
        raise ValidationError(
            "A valid assistant action is required."
        )

    now = timezone.now()

    if (
        action.expires_at is None
        or action.expires_at > now
        or action.status not in PENDING_ACTION_STATUSES
    ):
        return False

    updated = AssistantAction.objects.filter(
        pk=action.pk,
        status__in=PENDING_ACTION_STATUSES,
        expires_at__lte=now,
    ).update(
        status=AssistantAction.Status.EXPIRED,
        updated_at=now,
    )

    if updated:
        action.status = AssistantAction.Status.EXPIRED

    return bool(updated)

# ============================================================
# ACTION VALIDATION BEFORE CONFIRMATION
# ============================================================

def validate_action_for_confirmation(action, user):
    """
    Validate an action before accepting user confirmation.

    Only an owned, unexpired PROPOSED action can be confirmed.
    """

    validate_action_ownership(
        action=action,
        user=user,
    )

    validate_action_name(action.action_name)

    validate_action_description(action.description)

    validate_action_payload(action.payload)

    validate_action_expiry(action)

    validate_action_status(
        action=action,
        required_status=AssistantAction.Status.PROPOSED,
    )

    return action

# ============================================================
# ACTION VALIDATION BEFORE EXECUTION
# ============================================================

def validate_action_for_execution(action, user):
    """
    Validate an action immediately before execution.

    The action must:
    - Belong to the authenticated user.
    - Match the user's current assistant role.
    - Be explicitly confirmed.
    - Not have expired.
    - Have a valid action name.
    - Have a valid description.
    - Have a valid structured payload.

    The executor must still perform registry-level permission
    checks, execution-lease checks and business-specific validation.
    """

    validate_action_ownership(
        action=action,
        user=user,
    )

    validate_action_name(action.action_name)

    validate_action_description(action.description)

    validate_action_payload(action.payload)

    validate_action_expiry(action)

    validate_action_status(
        action=action,
        required_status=AssistantAction.Status.CONFIRMED,
    )

    return action

# ============================================================
# ACTION PROPOSAL VALIDATION
# ============================================================

def validate_action_proposal(
    user,
    agent_type,
    action_name,
    description,
    payload,
):
    """
    Validate an AI-generated action proposal before persistence.

    This function does not create an AssistantAction record.

    Guest users cannot propose executable business operations.
    """

    agent_type = validate_agent_access(
        user=user,
        agent_type=agent_type,
    )

    if agent_type == GUEST:
        raise PermissionDenied(
            "Guest users cannot propose business operations."
        )

    action_name = validate_action_name(action_name)

    description = validate_action_description(description)

    payload = validate_action_payload(payload)

    return {
        "agent_type": agent_type,
        "action_name": action_name,
        "description": description,
        "payload": payload,
    }

# ============================================================
# COMPATIBILITY HELPERS
# ============================================================

def get_user_agent_type(user):
    """
    Return the user's effective AI agent type.

    Anonymous users receive GUEST.
    Authenticated users must be active and have a supported role.
    """

    if is_guest(user):
        return GUEST

    return get_user_role(user)

def require_business_user(user):
    """
    Require an active CUSTOMER, VENDOR or RIDER account.
    """

    return get_user_role(user)

def is_supported_business_role(role):
    """
    Check whether a role is a supported business role.
    """

    if not isinstance(role, str):
        return False

    return role.strip().upper() in SUPPORTED_BUSINESS_ROLES