
"""
GASLINK / FLAMORA AI Assistant
Action Approval Management

Responsibilities:
- Create action proposals.
- Retrieve actions belonging to authenticated users.
- Confirm or reject proposed actions.
- Expire overdue proposals and confirmed actions.
- Atomically claim confirmed actions for execution.
- Record successful or failed execution.
- Enforce conversation and action ownership.
- Enforce execution-token ownership.
- Use the shared actions/validators.py validation layer.

SECURITY RULES:
- Guests cannot approve business actions.
- Gemini cannot approve actions on behalf of users.
- CONFIRMED does not mean EXECUTED.
- Only the executor should claim and execute actions.
- Execution claims use unique tokens and expiring leases.
- Expired execution leases are never automatically retried.
- This module manages approval and execution state.
- This module never executes business operations.
"""

import json
import logging
import uuid

from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.utils import timezone

from ai_assistant.models import (
    AssistantAction,
    Conversation,
    Message,
)

from ai_assistant.actions.validators import (
    require_active_user,
    validate_action_ownership,
    validate_action_proposal,
    validate_action_for_confirmation,
    validate_action_for_execution,
    validate_action_status,
    validate_action_expiry,
    validate_conversation_ownership,
)

logger = logging.getLogger(__name__)

# ==========================================================
# CONFIGURATION
# ==========================================================

DEFAULT_EXPIRY_MINUTES = 10
MAX_EXPIRY_MINUTES = 60

DEFAULT_EXECUTION_LEASE_SECONDS = 120
MAX_EXECUTION_LEASE_SECONDS = 900

MAX_RESULT_SIZE = 20_000
MAX_ERROR_MESSAGE_LENGTH = 1000

FINAL_STATUSES = {
    AssistantAction.Status.REJECTED,
    AssistantAction.Status.EXECUTED,
    AssistantAction.Status.FAILED,
    AssistantAction.Status.EXPIRED,
}

# ==========================================================
# AUTHENTICATION AND VALIDATION
# ==========================================================

def _require_authenticated_user(user):
    """
    Require an active authenticated user with a supported
    business role.
    """
    return require_active_user(user)

def _validate_conversation_ownership(user, conversation):
    """Ensure the conversation belongs to the authenticated user."""

    if conversation is None:
        raise ValidationError(
            "Conversation was not provided."
        )

    return validate_conversation_ownership(
        conversation=conversation,
        user=user,
    )

def _validate_expiry_minutes(minutes):
    """Validate proposal expiry duration."""

    if not isinstance(minutes, int) or isinstance(minutes, bool):
        raise ValidationError(
            "Expiry duration must be a whole number of minutes."
        )

    if not 1 <= minutes <= MAX_EXPIRY_MINUTES:
        raise ValidationError(
            f"Expiry must be between 1 and {MAX_EXPIRY_MINUTES} minutes."
        )

    return minutes

def _validate_lease_seconds(seconds):
    """Validate execution lease duration."""

    if not isinstance(seconds, int) or isinstance(seconds, bool):
        raise ValidationError(
            "Execution lease must be a whole number of seconds."
        )

    if not 1 <= seconds <= MAX_EXECUTION_LEASE_SECONDS:
        raise ValidationError(
            "Execution lease must be between "
            f"1 and {MAX_EXECUTION_LEASE_SECONDS} seconds."
        )

    return seconds

def _validate_execution_result(result):
    """
    Validate a result before storing it.

    Results may contain server-generated identifiers.
    """

    if result is None:
        result = {}

    if not isinstance(result, dict):
        raise ValidationError(
            "Execution result must be a JSON object."
        )

    try:
        serialized = json.dumps(
            result,
            ensure_ascii=False,
            allow_nan=False,
        )

    except (TypeError, ValueError, OverflowError) as exc:
        raise ValidationError(
            "Execution result must contain valid JSON data."
        ) from exc

    if len(serialized.encode("utf-8")) > MAX_RESULT_SIZE:
        raise ValidationError(
            "Execution result is too large."
        )

    return result

def _validate_error_message(error_message):
    """Normalize an execution failure message."""

    if not isinstance(error_message, str):
        error_message = str(error_message)

    error_message = error_message.strip()

    if not error_message:
        error_message = "Action execution failed."

    return error_message[:MAX_ERROR_MESSAGE_LENGTH]

def _validate_execution_token(execution_token):
    """Normalize and validate an execution token."""

    if isinstance(execution_token, uuid.UUID):
        return execution_token

    if not isinstance(execution_token, str):
        raise ValidationError(
            "A valid execution token is required."
        )

    try:
        return uuid.UUID(execution_token.strip())

    except (ValueError, TypeError, AttributeError) as exc:
        raise ValidationError(
            "The execution token is invalid."
        ) from exc

def _require_row_lock_support():
    """
    Require database row-locking support for execution claims.

    SQLite is not supported for live action execution.
    """

    if not connection.features.has_select_for_update:
        raise ValidationError(
            "Execution claims require a database that supports "
            "SELECT FOR UPDATE. Configure PostgreSQL before "
            "enabling live AI business actions."
        )

def _require_atomic_transaction():
    """Ensure lock-based helpers run inside atomic transactions."""

    if not connection.in_atomic_block:
        raise RuntimeError(
            "This operation must run inside transaction.atomic()."
        )

# ==========================================================
# ACTION OWNERSHIP AND LOCKING
# ==========================================================

def _get_locked_action(user, action_id):
    """
    Retrieve and lock an action belonging to the current user.

    Must be called inside transaction.atomic().
    """

    _require_authenticated_user(user)
    _require_atomic_transaction()

    try:
        action = (
            AssistantAction.objects
            .select_for_update()
            .select_related(
                "conversation",
                "message",
            )
            .get(
                pk=action_id,
                conversation__user=user,
            )
        )

    except AssistantAction.DoesNotExist as exc:
        raise ValidationError(
            "The requested action could not be found."
        ) from exc

    validate_action_ownership(
        action=action,
        user=user,
    )

    return action

def _get_action_for_user_without_lock(user, action_id):
    """Retrieve an action owned by the authenticated user."""

    _require_authenticated_user(user)

    try:
        action = (
            AssistantAction.objects
            .select_related(
                "conversation",
                "message",
            )
            .get(
                pk=action_id,
                conversation__user=user,
            )
        )

    except AssistantAction.DoesNotExist as exc:
        raise ValidationError(
            "The requested action could not be found."
        ) from exc

    validate_action_ownership(
        action=action,
        user=user,
    )

    return action

def _require_execution_claim(action, execution_token):
    """
    Verify that the supplied token belongs to the current
    active execution claim.

    An expired lease cannot be completed by a stale worker.
    """

    token = _validate_execution_token(execution_token)

    if action.status != AssistantAction.Status.EXECUTING:
        raise ValidationError(
            "This action does not have an active execution claim."
        )

    if action.execution_token is None:
        raise ValidationError(
            "This action has no valid execution token."
        )

    if action.execution_token != token:
        raise ValidationError(
            "The execution token does not match this action."
        )

    if not action.execution_lease_expires_at:
        raise ValidationError(
            "This action has no valid execution lease."
        )

    if action.execution_lease_expires_at <= timezone.now():
        raise ValidationError(
            "The execution lease has expired. "
            "This action requires reconciliation before completion."
        )

    return token

# ==========================================================
# ACTION RETRIEVAL
# ==========================================================

def get_action_for_user(user, action_id):
    """
    Retrieve an action only when its conversation belongs
    to the authenticated user.
    """

    return _get_action_for_user_without_lock(
        user=user,
        action_id=action_id,
    )

# ==========================================================
# CREATE ACTION PROPOSAL
# ==========================================================

def propose_action(
    user,
    conversation,
    action_name,
    description,
    payload=None,
    message=None,
    expires_in_minutes=DEFAULT_EXPIRY_MINUTES,
):
    """
    Create a new action proposal.

    The action remains PROPOSED until the user explicitly
    confirms or rejects it.

    This function does not execute business operations.
    """

    _require_authenticated_user(user)

    _validate_conversation_ownership(
        user=user,
        conversation=conversation,
    )

    expires_in_minutes = _validate_expiry_minutes(
        expires_in_minutes
    )

    if message is not None:
        if message.conversation_id != conversation.pk:
            raise ValidationError(
                "The message does not belong to this conversation."
            )

    with transaction.atomic():

        try:
            locked_conversation = (
                Conversation.objects
                .select_for_update()
                .get(pk=conversation.pk)
            )

        except Conversation.DoesNotExist as exc:
            raise ValidationError(
                "The conversation could not be found."
            ) from exc

        _validate_conversation_ownership(
            user=user,
            conversation=locked_conversation,
        )

        validated = validate_action_proposal(
            user=user,
            agent_type=locked_conversation.agent_type,
            action_name=action_name,
            description=description,
            payload=payload,
        )

        message_id = None

        if message is not None:
            try:
                linked_message = Message.objects.get(
                    pk=message.pk,
                    conversation=locked_conversation,
                )

            except Message.DoesNotExist as exc:
                raise ValidationError(
                    "The message does not belong to this conversation."
                ) from exc

            message_id = linked_message.pk

        expires_at = timezone.now() + timedelta(
            minutes=expires_in_minutes
        )

        action = AssistantAction.objects.create(
            conversation=locked_conversation,
            message_id=message_id,
            action_name=validated["action_name"],
            description=validated["description"],
            payload=validated["payload"],
            status=AssistantAction.Status.PROPOSED,
            expires_at=expires_at,
        )

        logger.info(
            "GASLINK AI proposal created. "
            "Action ID: %s, action name: %s, user ID: %s",
            action.pk,
            action.action_name,
            user.pk,
        )

        return action

# ==========================================================
# EXPIRE ACTION
# ==========================================================

def expire_action(action):
    """
    Mark an overdue PROPOSED or CONFIRMED action as EXPIRED.

    EXECUTING actions are deliberately excluded.

    An expired execution lease does not prove that the
    business operation failed or was never performed.
    """

    if not isinstance(action, AssistantAction):
        raise ValidationError(
            "A valid AssistantAction instance is required."
        )

    with transaction.atomic():

        try:
            locked_action = (
                AssistantAction.objects
                .select_for_update()
                .get(pk=action.pk)
            )

        except AssistantAction.DoesNotExist as exc:
            raise ValidationError(
                "The requested action could not be found."
            ) from exc

        if locked_action.status in FINAL_STATUSES:
            return locked_action

        if locked_action.status not in {
            AssistantAction.Status.PROPOSED,
            AssistantAction.Status.CONFIRMED,
        }:
            return locked_action

        if (
            locked_action.expires_at
            and locked_action.expires_at <= timezone.now()
        ):
            locked_action.status = AssistantAction.Status.EXPIRED

            locked_action.save(
                update_fields=[
                    "status",
                    "updated_at",
                ]
            )

            logger.info(
                "GASLINK AI action expired. Action ID: %s",
                locked_action.pk,
            )

        return locked_action

# ==========================================================
# CONFIRM ACTION
# ==========================================================

def confirm_action(user, action_id):
    """
    Confirm a proposed action.

    Changes:
        PROPOSED -> CONFIRMED

    Does not execute the action.
    """

    _require_authenticated_user(user)

    expiry_error = None
    confirmed_action = None

    with transaction.atomic():

        action = _get_locked_action(
            user=user,
            action_id=action_id,
        )

        try:
            validate_action_for_confirmation(
                action=action,
                user=user,
            )

        except ValidationError as exc:
            if action.status == AssistantAction.Status.EXPIRED:
                expiry_error = exc
            else:
                raise

        if expiry_error is None:

            action.status = AssistantAction.Status.CONFIRMED
            action.confirmed_at = timezone.now()

            action.save(
                update_fields=[
                    "status",
                    "confirmed_at",
                    "updated_at",
                ]
            )

            confirmed_action = action

            logger.info(
                "GASLINK AI action confirmed. "
                "Action ID: %s, user ID: %s",
                action.pk,
                user.pk,
            )

    if expiry_error is not None:
        raise expiry_error

    return confirmed_action

# ==========================================================
# REJECT ACTION
# ==========================================================

def reject_action(user, action_id):
    """
    Reject a proposed action.

    Changes:
        PROPOSED -> REJECTED

    Confirmed, executing and final actions cannot be rejected.
    """

    _require_authenticated_user(user)

    expiry_error = None
    rejected_action = None

    with transaction.atomic():

        action = _get_locked_action(
            user=user,
            action_id=action_id,
        )

        try:
            validate_action_expiry(
                action,
                mark_expired=True,
            )

        except ValidationError as exc:
            if action.status == AssistantAction.Status.EXPIRED:
                expiry_error = exc
            else:
                raise

        if expiry_error is None:

            validate_action_status(
                action,
                AssistantAction.Status.PROPOSED,
            )

            action.status = AssistantAction.Status.REJECTED

            action.save(
                update_fields=[
                    "status",
                    "updated_at",
                ]
            )

            rejected_action = action

            logger.info(
                "GASLINK AI action rejected. "
                "Action ID: %s, user ID: %s",
                action.pk,
                user.pk,
            )

    if expiry_error is not None:
        raise expiry_error

    return rejected_action

# ==========================================================
# GET CONFIRMED ACTION
# ==========================================================

def get_confirmed_action_for_execution(user, action_id):
    """
    Retrieve a confirmed action for inspection.

    This is not an execution claim.

    The executor must call claim_action_for_execution()
    before performing a business operation.
    """

    _require_authenticated_user(user)

    expiry_error = None
    confirmed_action = None

    with transaction.atomic():

        action = _get_locked_action(
            user=user,
            action_id=action_id,
        )

        try:
            validate_action_for_execution(
                action=action,
                user=user,
            )

        except ValidationError as exc:
            if action.status == AssistantAction.Status.EXPIRED:
                expiry_error = exc
            else:
                raise

        if expiry_error is None:
            confirmed_action = action

    if expiry_error is not None:
        raise expiry_error

    return confirmed_action

# ==========================================================
# CLAIM ACTION FOR EXECUTION
# ==========================================================

def claim_action_for_execution(
    user,
    action_id,
    lease_seconds=DEFAULT_EXECUTION_LEASE_SECONDS,
):
    """
    Atomically claim a confirmed action for execution.

    Changes:
        CONFIRMED -> EXECUTING

    Generates:
        - A unique execution token.
        - An execution start timestamp.
        - An execution lease expiry.
        - An incremented execution attempt count.

    The executor must retain the returned execution_token
    and provide it when recording success or failure.

    An already EXECUTING action cannot be claimed again.

    Expired execution leases are not automatically reclaimed.
    They require reconciliation.

    Requires database row-locking support.
    """

    _require_authenticated_user(user)

    lease_seconds = _validate_lease_seconds(
        lease_seconds
    )

    _require_row_lock_support()

    expiry_error = None
    claimed_action = None

    with transaction.atomic():

        action = _get_locked_action(
            user=user,
            action_id=action_id,
        )

        if action.status == AssistantAction.Status.EXECUTING:

            if action.has_active_execution_lease:
                raise ValidationError(
                    "This action is already being executed."
                )

            raise ValidationError(
                "This action has an expired execution lease. "
                "It requires reconciliation before any retry."
            )

        try:
            validate_action_for_execution(
                action=action,
                user=user,
            )

        except ValidationError as exc:
            if action.status == AssistantAction.Status.EXPIRED:
                expiry_error = exc
            else:
                raise

        if expiry_error is None:

            now = timezone.now()

            action.status = AssistantAction.Status.EXECUTING
            action.execution_token = uuid.uuid4()
            action.execution_started_at = now

            action.execution_lease_expires_at = (
                now + timedelta(seconds=lease_seconds)
            )

            action.execution_attempts += 1

            action.save(
                update_fields=[
                    "status",
                    "execution_token",
                    "execution_started_at",
                    "execution_lease_expires_at",
                    "execution_attempts",
                    "updated_at",
                ]
            )

            claimed_action = action

            logger.info(
                "GASLINK AI action claimed. "
                "Action ID: %s, user ID: %s, attempt: %s",
                action.pk,
                user.pk,
                action.execution_attempts,
            )

    if expiry_error is not None:
        raise expiry_error

    return claimed_action

# ==========================================================
# MARK ACTION AS EXECUTED
# ==========================================================

def mark_action_executed(
    user,
    action_id,
    execution_token,
    result=None,
):
    """
    Mark a claimed action as successfully executed.

    Only the worker holding the current, unexpired execution
    token may complete the action.

    Call only after the business operation has completed.

    Changes:
        EXECUTING -> EXECUTED
    """

    _require_authenticated_user(user)

    execution_token = _validate_execution_token(
        execution_token
    )

    result = _validate_execution_result(result)

    with transaction.atomic():

        action = _get_locked_action(
            user=user,
            action_id=action_id,
        )

        _require_execution_claim(
            action=action,
            execution_token=execution_token,
        )

        action.status = AssistantAction.Status.EXECUTED
        action.result = result
        action.executed_at = timezone.now()

        # Retain token for audit.
        # Clear lease after successful execution.
        action.execution_lease_expires_at = None

        action.save(
            update_fields=[
                "status",
                "result",
                "executed_at",
                "execution_lease_expires_at",
                "updated_at",
            ]
        )

        logger.info(
            "GASLINK AI action executed. "
            "Action ID: %s, user ID: %s",
            action.pk,
            user.pk,
        )

        return action

# ==========================================================
# MARK ACTION AS FAILED
# ==========================================================

def mark_action_failed(
    user,
    action_id,
    execution_token,
    error_message,
):
    """
    Record a failed execution attempt.

    Only the worker holding the current, unexpired execution
    token may mark the action as failed.

    Changes:
        EXECUTING -> FAILED

    Failed actions are not automatically retried.
    """

    _require_authenticated_user(user)

    execution_token = _validate_execution_token(
        execution_token
    )

    error_message = _validate_error_message(
        error_message
    )

    with transaction.atomic():

        action = _get_locked_action(
            user=user,
            action_id=action_id,
        )

        _require_execution_claim(
            action=action,
            execution_token=execution_token,
        )

        action.status = AssistantAction.Status.FAILED

        action.result = {
            "success": False,
            "error": error_message,
        }

        action.execution_lease_expires_at = None

        action.save(
            update_fields=[
                "status",
                "result",
                "execution_lease_expires_at",
                "updated_at",
            ]
        )

        logger.warning(
            "GASLINK AI action failed. "
            "Action ID: %s, user ID: %s",
            action.pk,
            user.pk,
        )

        return action