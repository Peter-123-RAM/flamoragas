
"""
GASLINK / FLAMORA AI Assistant
Secure Business Action Execution Engine

Responsibilities:
- Execute explicitly confirmed AI business actions.
- Verify authenticated user, action ownership and approval status.
- Enforce role-based mutation permissions.
- Validate stored action payloads against registered schemas.
- Atomically claim actions before execution.
- Invoke only trusted handlers registered by the application.
- Record execution results and failures using execution tokens.
- Require database support for row-level locking.

SECURITY RULES:
- Gemini never executes business actions directly.
- Users cannot execute actions belonging to other users.
- Guests, ADMIN and SUPERUSER accounts cannot execute mutations.
- Only registered mutation actions can be executed.
- Read-only tools cannot be executed through this engine.
- Only confirmed and unexpired actions can be executed.
- The authenticated user is always supplied by the server.
- AI payloads cannot supply user or ownership identities.
- Handler failures are recorded separately from validation failures.
- Completion and failure recording require the execution token.

IMPORTANT:
- Business handlers must call existing application services.
- Do not duplicate payment, order, stock or delivery logic here.
- External side effects cannot automatically be rolled back.
- Database locking is not an exactly-once execution guarantee.
- Expired execution leases must be reconciled, not automatically retried.
"""

import json
import logging
import math

from django.core.exceptions import (
    PermissionDenied,
    ValidationError,
)
from django.db import connection

from ai_assistant.models import AssistantAction

from ai_assistant.actions.approvals import (
    get_action_for_user,
    claim_action_for_execution,
    mark_action_executed,
    mark_action_failed,
)

from ai_assistant.actions.registry import TOOL_REGISTRY

from ai_assistant.actions.validators import (
    require_active_user,
    get_user_role,
    validate_action_ownership,
    validate_action_for_execution,
    validate_action_payload,
    validate_registered_action_role,
)


logger = logging.getLogger(__name__)


# ==========================================================
# CONFIGURATION
# ==========================================================

MAX_PAYLOAD_SIZE = 20_000
MAX_RESULT_SIZE = 20_000
MAX_SCHEMA_DEPTH = 8

MUTATION_ACCESS_MODES = {
    "WRITE",
    "MUTATION",
    "ACTION",
}

READ_ONLY_ACCESS_MODES = {
    "READ_ONLY",
    "READ",
    "QUERY",
}

FORBIDDEN_AGENT_TYPES = {
    "GUEST",
    "ADMIN",
    "SUPERUSER",
}

SUPPORTED_AGENT_TYPES = {
    "CUSTOMER",
    "VENDOR",
    "RIDER",
}

# These values must never be supplied by an AI-generated payload.
#
# The authenticated user and ownership relationships must always
# be resolved by trusted server-side business handlers.
FORBIDDEN_IDENTITY_FIELDS = {
    "user",
    "user_id",
    "owner",
    "owner_id",
    "owner_user",
    "owner_user_id",
    "vendor",
    "vendor_id",
    "customer",
    "customer_id",
    "rider",
    "rider_id",
    "account",
    "account_id",
    "created_by",
    "created_by_id",
    "updated_by",
    "updated_by_id",
}


# ==========================================================
# USER VALIDATION
# ==========================================================

def _require_active_user(user):
    """
    Require an active authenticated CUSTOMER, VENDOR or RIDER.

    ADMIN, SUPERUSER, GUEST and inactive accounts are excluded.
    """

    require_active_user(user)

    role = get_user_role(user)
    role = str(role or "").strip().upper()

    if role in FORBIDDEN_AGENT_TYPES:
        raise PermissionDenied(
            "This account cannot execute business actions."
        )

    if role not in SUPPORTED_AGENT_TYPES:
        raise PermissionDenied(
            "Your account role is not supported for action execution."
        )

    return role


# ==========================================================
# DATABASE SAFETY
# ==========================================================

def _require_row_lock_support():
    """
    Require database support for SELECT FOR UPDATE.

    PostgreSQL is required for the execution-claim strategy.
    SQLite must not be used for live business mutations.
    """

    if not connection.features.has_select_for_update:
        raise PermissionDenied(
            "Business action execution is disabled because the "
            "current database does not support row-level locking. "
            "Configure PostgreSQL before enabling live business "
            "mutations."
        )


# ==========================================================
# JSON VALIDATION
# ==========================================================

def _validate_json_object(
    data,
    label="Data",
    max_size=MAX_PAYLOAD_SIZE,
):
    """
    Validate JSON serializability and maximum payload size.
    """

    if not isinstance(data, dict):
        raise ValidationError(
            f"{label} must be a JSON object."
        )

    try:
        serialized = json.dumps(
            data,
            ensure_ascii=False,
            allow_nan=False,
        )

    except (TypeError, ValueError, OverflowError) as exc:
        raise ValidationError(
            f"{label} contains unsupported data."
        ) from exc

    if len(serialized.encode("utf-8")) > max_size:
        raise ValidationError(
            f"{label} exceeds the allowed size."
        )

    return data


def _validate_identity_fields(value, path="payload"):
    """
    Reject ownership and account identity fields recursively.

    This prevents AI-generated data from attempting to choose
    which user, vendor, customer or rider owns an operation.
    """

    if isinstance(value, dict):

        for key, nested_value in value.items():

            normalized_key = str(key).strip().lower()

            if normalized_key in FORBIDDEN_IDENTITY_FIELDS:
                raise ValidationError(
                    f"'{path}.{key}' is a protected identity field "
                    "and cannot be supplied by the AI assistant."
                )

            _validate_identity_fields(
                nested_value,
                path=f"{path}.{key}",
            )

    elif isinstance(value, list):

        for index, item in enumerate(value):

            _validate_identity_fields(
                item,
                path=f"{path}[{index}]",
            )


def _validate_payload(payload):
    """
    Revalidate stored action data.

    This protects execution against corrupted or manually modified
    database records.
    """

    if payload is None:
        payload = {}

    if not isinstance(payload, dict):
        raise ValidationError(
            "Action payload must be a JSON object."
        )

    _validate_json_object(
        payload,
        label="Action payload",
        max_size=MAX_PAYLOAD_SIZE,
    )

    _validate_identity_fields(payload)

    validated_payload = validate_action_payload(payload)

    if not isinstance(validated_payload, dict):
        raise ValidationError(
            "The validated action payload must be a JSON object."
        )

    _validate_json_object(
        validated_payload,
        label="Validated action payload",
        max_size=MAX_PAYLOAD_SIZE,
    )

    _validate_identity_fields(validated_payload)

    return validated_payload


def _serialize_result(result):
    """
    Convert handler output into JSON-compatible data.

    UUID, Decimal and datetime values are converted to strings.
    """

    if result is None:
        result = {}

    if not isinstance(result, dict):
        result = {
            "data": result,
        }

    try:
        serialized = json.dumps(
            result,
            ensure_ascii=False,
            allow_nan=False,
            default=str,
        )

    except (TypeError, ValueError, OverflowError) as exc:
        raise ValidationError(
            "The action handler returned an invalid result."
        ) from exc

    if len(serialized.encode("utf-8")) > MAX_RESULT_SIZE:
        raise ValidationError(
            "The action result is too large to store."
        )

    try:
        normalized = json.loads(serialized)

    except (TypeError, ValueError) as exc:
        raise ValidationError(
            "The action result could not be normalized."
        ) from exc

    if not isinstance(normalized, dict):
        raise ValidationError(
            "The normalized action result must be an object."
        )

    return normalized


# ==========================================================
# REGISTRY ACCESS
# ==========================================================

def _get_registry_entry(action_name):
    """
    Retrieve a registered action definition.

    The registry is trusted application configuration.
    AI payloads cannot select or supply executable handlers.
    """

    if (
        not isinstance(action_name, str)
        or not action_name.strip()
    ):
        raise ValidationError(
            "Invalid action name."
        )

    normalized_name = action_name.strip()

    if normalized_name != action_name:
        raise ValidationError(
            "The stored action name is invalid."
        )

    if not isinstance(TOOL_REGISTRY, dict):
        raise ValidationError(
            "The action registry has an invalid configuration."
        )

    entry = TOOL_REGISTRY.get(normalized_name)

    if not isinstance(entry, dict):
        raise ValidationError(
            f"Action '{normalized_name}' is not registered."
        )

    return entry


def _get_action_handler(entry):
    """
    Retrieve the internal Python handler.

    Executable functions must never come from Gemini or payload data.
    """

    handler = entry.get("handler")

    if not callable(handler):
        raise ValidationError(
            "This action has no registered execution handler."
        )

    return handler


def _get_allowed_agents(entry):
    """
    Retrieve and validate the action's permitted agent roles.
    """

    agents = entry.get("allowed_agents")

    if isinstance(agents, str):
        agents = [agents]

    if not isinstance(
        agents,
        (list, tuple, set, frozenset),
    ):
        raise PermissionDenied(
            "This action has no valid agent permissions."
        )

    normalized = {
        str(agent).strip().upper()
        for agent in agents
        if str(agent).strip()
    }

    if not normalized:
        raise PermissionDenied(
            "This action has no permitted agents."
        )

    if normalized.intersection(FORBIDDEN_AGENT_TYPES):
        raise PermissionDenied(
            "This action contains unsupported agent permissions."
        )

    if not normalized.issubset(SUPPORTED_AGENT_TYPES):
        raise PermissionDenied(
            "This action contains an unsupported agent role."
        )

    return normalized


def _validate_registry_permissions(
    entry,
    user,
    user_role,
    action,
):
    """
    Verify that the registry explicitly permits this mutation.
    """

    access_mode = str(
        entry.get("access_mode", "")
    ).strip().upper()

    if access_mode in READ_ONLY_ACCESS_MODES:
        raise PermissionDenied(
            "Read-only tools cannot be executed as business actions."
        )

    if access_mode not in MUTATION_ACCESS_MODES:
        raise PermissionDenied(
            "This action has no approved mutation classification."
        )

    if entry.get("requires_approval") is not True:
        raise PermissionDenied(
            "This action does not require explicit user approval."
        )

    allowed_agents = _get_allowed_agents(entry)

    conversation = getattr(action, "conversation", None)

    if conversation is None:
        raise PermissionDenied(
            "This action is not associated with a valid conversation."
        )

    conversation_agent = str(
        getattr(conversation, "agent_type", "")
    ).strip().upper()

    if conversation_agent != user_role:
        raise PermissionDenied(
            "Your account role does not match this action's conversation."
        )

    if conversation_agent not in allowed_agents:
        raise PermissionDenied(
            "Your account is not permitted to execute this action."
        )

    validate_registered_action_role(
        user=user,
        agent_type=conversation_agent,
        allowed_agents=allowed_agents,
    )


# ==========================================================
# JSON SCHEMA VALIDATION
# ==========================================================

def _validate_schema_integer(value, field_name):
    """
    Validate schema numeric constraints.
    """

    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(
            f"The schema constraint for '{field_name}' is invalid."
        )

    return value


def _validate_value(
    value,
    schema,
    field_name,
    depth=0,
):
    """
    Validate a value against the supported JSON Schema subset.
    """

    if depth > MAX_SCHEMA_DEPTH:
        raise ValidationError(
            f"The schema for '{field_name}' is too deeply nested."
        )

    if not isinstance(schema, dict):
        raise ValidationError(
            f"The schema for '{field_name}' is invalid."
        )

    expected_type = schema.get("type")

    if expected_type == "string":

        if not isinstance(value, str):
            raise ValidationError(
                f"'{field_name}' must be a string."
            )

        min_length = _validate_schema_integer(
            schema.get("minLength", 0),
            field_name,
        )

        max_length = _validate_schema_integer(
            schema.get("maxLength", 5000),
            field_name,
        )

        if min_length < 0 or max_length < min_length:
            raise ValidationError(
                f"The string limits for '{field_name}' are invalid."
            )

        if len(value) < min_length:
            raise ValidationError(
                f"'{field_name}' is too short."
            )

        if len(value) > max_length:
            raise ValidationError(
                f"'{field_name}' is too long."
            )

    elif expected_type == "integer":

        if not isinstance(value, int) or isinstance(value, bool):
            raise ValidationError(
                f"'{field_name}' must be an integer."
            )

        minimum = schema.get("minimum")
        maximum = schema.get("maximum")

        if minimum is not None:
            minimum = _validate_schema_integer(
                minimum,
                field_name,
            )

            if value < minimum:
                raise ValidationError(
                    f"'{field_name}' is below the minimum."
                )

        if maximum is not None:
            maximum = _validate_schema_integer(
                maximum,
                field_name,
            )

            if value > maximum:
                raise ValidationError(
                    f"'{field_name}' exceeds the maximum."
                )

    elif expected_type == "number":

        if (
            not isinstance(value, (int, float))
            or isinstance(value, bool)
        ):
            raise ValidationError(
                f"'{field_name}' must be a number."
            )

        try:
            finite = math.isfinite(value)

        except (TypeError, ValueError, OverflowError):
            finite = False

        if not finite:
            raise ValidationError(
                f"'{field_name}' must be a finite number."
            )

        minimum = schema.get("minimum")
        maximum = schema.get("maximum")

        if minimum is not None:

            if (
                isinstance(minimum, bool)
                or not isinstance(minimum, (int, float))
                or not math.isfinite(minimum)
            ):
                raise ValidationError(
                    f"The minimum for '{field_name}' is invalid."
                )

            if value < minimum:
                raise ValidationError(
                    f"'{field_name}' is below the minimum."
                )

        if maximum is not None:

            if (
                isinstance(maximum, bool)
                or not isinstance(maximum, (int, float))
                or not math.isfinite(maximum)
            ):
                raise ValidationError(
                    f"The maximum for '{field_name}' is invalid."
                )

            if value > maximum:
                raise ValidationError(
                    f"'{field_name}' exceeds the maximum."
                )

    elif expected_type == "boolean":

        if not isinstance(value, bool):
            raise ValidationError(
                f"'{field_name}' must be true or false."
            )

    elif expected_type == "array":

        if not isinstance(value, list):
            raise ValidationError(
                f"'{field_name}' must be a list."
            )

        min_items = _validate_schema_integer(
            schema.get("minItems", 0),
            field_name,
        )

        max_items = _validate_schema_integer(
            schema.get("maxItems", 200),
            field_name,
        )

        if min_items < 0 or max_items < min_items:
            raise ValidationError(
                f"The item limits for '{field_name}' are invalid."
            )

        if len(value) < min_items:
            raise ValidationError(
                f"'{field_name}' contains too few items."
            )

        if len(value) > max_items:
            raise ValidationError(
                f"'{field_name}' contains too many items."
            )

        item_schema = schema.get("items")

        if item_schema is not None:

            for index, item in enumerate(value):

                _validate_value(
                    value=item,
                    schema=item_schema,
                    field_name=f"{field_name}[{index}]",
                    depth=depth + 1,
                )

    elif expected_type == "object":

        if not isinstance(value, dict):
            raise ValidationError(
                f"'{field_name}' must be an object."
            )

        properties = schema.get("properties", {})
        required = schema.get("required", [])

        if not isinstance(properties, dict):
            raise ValidationError(
                f"The nested schema for '{field_name}' is invalid."
            )

        if not isinstance(required, list):
            raise ValidationError(
                f"The required fields for '{field_name}' are invalid."
            )

        if not all(isinstance(item, str) for item in required):
            raise ValidationError(
                f"The required fields for '{field_name}' are invalid."
            )

        for required_field in required:

            if required_field not in value:
                raise ValidationError(
                    f"Required field '{field_name}.{required_field}' "
                    "is missing."
                )

        unexpected = set(value.keys()) - set(properties.keys())

        if unexpected:
            raise ValidationError(
                f"Unexpected fields in '{field_name}': "
                + ", ".join(
                    sorted(str(key) for key in unexpected)
                )
            )

        for nested_name, nested_value in value.items():

            nested_schema = properties.get(nested_name)

            if nested_schema is None:
                raise ValidationError(
                    f"Field '{field_name}.{nested_name}' is not allowed."
                )

            _validate_value(
                value=nested_value,
                schema=nested_schema,
                field_name=f"{field_name}.{nested_name}",
                depth=depth + 1,
            )

    elif expected_type is not None:

        raise ValidationError(
            f"Unsupported schema type for '{field_name}'."
        )

    if "enum" in schema:

        allowed_values = schema["enum"]

        if not isinstance(allowed_values, list):
            raise ValidationError(
                f"The allowed values for '{field_name}' are invalid."
            )

        if value not in allowed_values:
            raise ValidationError(
                f"'{field_name}' contains an unsupported value."
            )


def _validate_payload_against_schema(payload, entry):
    """
    Validate the entire payload against the registered schema.
    """

    parameters = (
        entry.get("parameters")
        or entry.get("parameters_json_schema")
        or entry.get("schema")
        or {}
    )

    if not isinstance(parameters, dict):
        raise ValidationError(
            "The action has an invalid parameter schema."
        )

    if parameters.get("type", "object") != "object":
        raise ValidationError(
            "Action parameters must use an object schema."
        )

    properties = parameters.get("properties", {})
    required = parameters.get("required", [])

    if not isinstance(properties, dict):
        raise ValidationError(
            "The action parameter definitions are invalid."
        )

    if not isinstance(required, list):
        raise ValidationError(
            "The action required-field definitions are invalid."
        )

    if not all(isinstance(item, str) for item in required):
        raise ValidationError(
            "The action required-field definitions are invalid."
        )

    for field in required:

        if field not in properties:
            raise ValidationError(
                f"The registered required field '{field}' "
                "has no schema definition."
            )

        if field not in payload:
            raise ValidationError(
                f"Required action field '{field}' is missing."
            )

    unexpected = set(payload.keys()) - set(properties.keys())

    if unexpected:
        raise ValidationError(
            "Unexpected action fields: "
            + ", ".join(
                sorted(str(key) for key in unexpected)
            )
        )

    for field_name, value in payload.items():

        field_schema = properties.get(field_name)

        if field_schema is None:
            raise ValidationError(
                f"Action field '{field_name}' is not registered."
            )

        _validate_value(
            value=value,
            schema=field_schema,
            field_name=field_name,
        )

    return payload


# ==========================================================
# HANDLER EXECUTION
# ==========================================================

def _invoke_handler(handler, user, payload):
    """
    Invoke the registered business handler.

    The authenticated user is injected by the server.
    Payload data cannot replace the authenticated user.
    """

    if not callable(handler):
        raise ValidationError(
            "The registered action handler is invalid."
        )

    return handler(
        user,
        **payload,
    )


# ==========================================================
# FAILURE RECORDING
# ==========================================================

def _record_execution_failure(
    user,
    action_id,
    execution_token,
    exception,
):
    """
    Record a failure using the token associated with the claim.

    This function never retries the business operation.
    """

    logger.error(
        "GASLINK AI action execution failed. Action ID: %s",
        action_id,
        exc_info=(
            type(exception),
            exception,
            exception.__traceback__,
        ),
    )

    try:
        mark_action_failed(
            user=user,
            action_id=action_id,
            execution_token=execution_token,
            error_message=(
                "The business operation could not be confirmed as "
                "successfully completed. Check the relevant GASLINK "
                "record before attempting another operation."
            ),
        )

    except Exception:
        logger.exception(
            "Could not record the failed AI action. "
            "Action ID: %s. Manual reconciliation may be required.",
            action_id,
        )


# ==========================================================
# ACTION PREFLIGHT
# ==========================================================

def _prepare_action(user, user_role, action):
    """
    Validate the action definition and payload before claiming it.

    This function does not execute or claim the action.
    """

    validate_action_ownership(
        action=action,
        user=user,
    )

    validate_action_for_execution(
        action=action,
        user=user,
    )

    entry = _get_registry_entry(action.action_name)

    _validate_registry_permissions(
        entry=entry,
        user=user,
        user_role=user_role,
        action=action,
    )

    payload = _validate_payload(action.payload)

    _validate_payload_against_schema(
        payload=payload,
        entry=entry,
    )

    handler = _get_action_handler(entry)

    return entry, payload, handler


def _prepare_claimed_action(user, user_role, action):
    """
    Validate the freshly claimed action before invoking its handler.

    The action is already EXECUTING, so this function must not call
    validate_action_for_execution(), which expects confirmation.
    """

    if action.status != AssistantAction.Status.EXECUTING:
        raise ValidationError(
            "The action does not have an active execution claim."
        )

    if not action.execution_token:
        raise ValidationError(
            "The action has no execution token."
        )

    validate_action_ownership(
        action=action,
        user=user,
    )

    entry = _get_registry_entry(action.action_name)

    _validate_registry_permissions(
        entry=entry,
        user=user,
        user_role=user_role,
        action=action,
    )

    payload = _validate_payload(action.payload)

    _validate_payload_against_schema(
        payload=payload,
        entry=entry,
    )

    handler = _get_action_handler(entry)

    return entry, payload, handler


# ==========================================================
# ACTION EXECUTION
# ==========================================================

def execute_action(user, action_id):
    """
    Execute one explicitly confirmed business action.

    Execution sequence:

    1. Authenticate the user.
    2. Require database row-lock support.
    3. Retrieve the action owned by this user.
    4. Validate ownership, approval and expiry.
    5. Verify the registered mutation and permissions.
    6. Validate the action payload.
    7. Atomically claim the action.
    8. Revalidate the freshly claimed record.
    9. Invoke the registered handler outside the claim transaction.
    10. Record success or failure using the execution token.

    Returns:
        {
            "success": True,
            "action_id": "...",
            "action_name": "...",
            "status": "EXECUTED",
            "result": {}
        }

    This function does not guarantee exactly-once execution across
    external side effects or process crashes.
    """

    # ------------------------------------------------------
    # 1. Authenticate and authorize the user.
    # ------------------------------------------------------

    user_role = _require_active_user(user)

    # ------------------------------------------------------
    # 2. Require database row-lock support.
    # ------------------------------------------------------

    _require_row_lock_support()

    # ------------------------------------------------------
    # 3. Retrieve the action owned by this user.
    # ------------------------------------------------------

    action = get_action_for_user(
        user=user,
        action_id=action_id,
    )

    # ------------------------------------------------------
    # 4. Validate the action before claiming it.
    # ------------------------------------------------------

    _prepare_action(
        user=user,
        user_role=user_role,
        action=action,
    )

    action_name = action.action_name

    # ------------------------------------------------------
    # 5. Atomically claim the action.
    #
    # approvals.py must lock and re-fetch the action,
    # verify its current state and create a unique token.
    # ------------------------------------------------------

    claimed_action = claim_action_for_execution(
        user=user,
        action_id=action.pk,
    )

    execution_token = claimed_action.execution_token

    if not execution_token:
        # Never invoke a handler without a valid execution token.
        # Do not retry this action automatically.
        raise ValidationError(
            "The action was claimed without a valid execution token. "
            "Do not retry it automatically. Manual reconciliation "
            "is required."
        )

    # ------------------------------------------------------
    # 6. Revalidate the freshly claimed record.
    #
    # The handler has not started at this point.
    # ------------------------------------------------------

    try:

        if claimed_action.action_name != action_name:
            raise ValidationError(
                "The action definition changed during execution."
            )

        entry, payload, handler = _prepare_claimed_action(
            user=user,
            user_role=user_role,
            action=claimed_action,
        )

    except Exception as exc:

        # The handler has not started.
        # Record the failure using the claim token.
        _record_execution_failure(
            user=user,
            action_id=claimed_action.pk,
            execution_token=execution_token,
            exception=exc,
        )

        raise

    # ------------------------------------------------------
    # 7. Invoke the business handler.
    #
    # This deliberately happens outside the claim transaction.
    # The database lock must not be held while application
    # services or external services are running.
    # ------------------------------------------------------

    try:

        result = _invoke_handler(
            handler=handler,
            user=user,
            payload=payload,
        )

        result = _serialize_result(result)

    except Exception as exc:

        # A handler may have performed a side effect before raising.
        # FAILED does not prove that nothing happened.
        #
        # Never retry automatically.
        _record_execution_failure(
            user=user,
            action_id=claimed_action.pk,
            execution_token=execution_token,
            exception=exc,
        )

        raise ValidationError(
            "The requested operation could not be confirmed as "
            "successfully completed. Check the relevant GASLINK "
            "record before retrying."
        ) from exc

    # ------------------------------------------------------
    # 8. Record successful execution.
    #
    # The execution token prevents another worker from
    # completing this action using an outdated claim.
    # ------------------------------------------------------

    try:

        recorded_action = mark_action_executed(
            user=user,
            action_id=claimed_action.pk,
            execution_token=execution_token,
            result=result,
        )

    except Exception as exc:

        logger.exception(
            "The business handler returned, but GASLINK could not "
            "record the successful execution. Action ID: %s",
            claimed_action.pk,
        )

        # The business operation may already have succeeded.
        # Do not mark it failed or retry it automatically.
        raise ValidationError(
            "The business operation may have completed, but its "
            "execution status could not be recorded. Check the "
            "relevant GASLINK record before taking further action. "
            "Manual reconciliation may be required."
        ) from exc

    logger.info(
        "GASLINK AI action executed successfully. "
        "Action ID: %s, action name: %s, user ID: %s",
        recorded_action.pk,
        recorded_action.action_name,
        user.pk,
    )

    return {
        "success": True,
        "action_id": str(recorded_action.pk),
        "action_name": recorded_action.action_name,
        "status": recorded_action.status,
        "result": result,
    }


# ==========================================================
# EXECUTION STATUS
# ==========================================================

def get_execution_status(user, action_id):
    """
    Return the status of an action owned by the authenticated user.

    This function does not execute or modify the action.
    """

    _require_active_user(user)

    action = get_action_for_user(
        user=user,
        action_id=action_id,
    )

    validate_action_ownership(
        action=action,
        user=user,
    )

    return {
        "action_id": str(action.pk),
        "action_name": action.action_name,
        "description": action.description,
        "status": action.status,

        "created_at": (
            action.created_at.isoformat()
            if action.created_at
            else None
        ),

        "expires_at": (
            action.expires_at.isoformat()
            if action.expires_at
            else None
        ),

        "confirmed_at": (
            action.confirmed_at.isoformat()
            if action.confirmed_at
            else None
        ),

        "execution_started_at": (
            action.execution_started_at.isoformat()
            if action.execution_started_at
            else None
        ),

        "execution_lease_expires_at": (
            action.execution_lease_expires_at.isoformat()
            if action.execution_lease_expires_at
            else None
        ),

        "execution_attempts": action.execution_attempts,

        "executed_at": (
            action.executed_at.isoformat()
            if action.executed_at
            else None
        ),

        "result": action.result,
    }
