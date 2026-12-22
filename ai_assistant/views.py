
"""
GASLINK / FLAMORA AI Assistant
HTTP Views

Responsibilities:
- Display the public and authenticated AI chat page.
- Support guest and authenticated conversations.
- Route customers, vendors and riders to their assistants.
- Send messages to the AI service layer.
- Retrieve conversation history and messages.
- Rename and archive conversations.
- Enforce conversation ownership and agent isolation.
- Maintain secure guest-session ownership.
- Return consistent, private JSON responses.
- Log detailed server-side errors for debugging.

Security:
- Guests can access only conversations belonging to their session.
- Authenticated users can access only their own conversations.
- Customers, vendors and riders receive role-specific assistants.
- Admin accounts do not automatically receive an AI agent.
- Guest session identifiers are generated server-side.
- Business permissions and mutations are enforced by the service layer.
- No business mutation is executed directly from a view.
"""

import hashlib
import logging

from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST

from .agents import (
    CustomerAgent,
    VendorAgent,
    RiderAgent,
)

from .forms import (
    AssistantChatForm,
    ConversationRenameForm,
)

from .models import Conversation

from .permissions import (
    get_agent_type_for_user,
    is_guest_user,
    normalise_agent_type,
)

from .services import (
    AssistantError,
    AssistantValidationError,
    AssistantAccessError,
    AssistantConfigurationError,
    AssistantGenerationError,
    AssistantToolError,
    AssistantProposalError,
    get_user_conversations,
    get_user_conversation,
    get_conversation_messages,
    send_message,
    rename_conversation,
    archive_conversation,
)


logger = logging.getLogger(__name__)


# ============================================================
# CONSTANTS
# ============================================================

AGENT_REGISTRY = {
    "CUSTOMER": CustomerAgent,
    "VENDOR": VendorAgent,
    "RIDER": RiderAgent,
}

GUEST_AGENT_TYPE = "guest"

TRUE_VALUES = {
    "true",
    "1",
    "yes",
}


# ============================================================
# GUEST SESSION MANAGEMENT
# ============================================================

def _get_guest_session_hash(request):
    """
    Generate a SHA-256 hash from the current Django session key.

    The raw session key is never stored in a conversation.
    The browser never submits the session hash.
    """

    if not is_guest_user(request.user):
        return None

    try:
        if not request.session.session_key:
            request.session.create()

        session_key = request.session.session_key

        if not session_key:
            raise AssistantConfigurationError(
                "Your guest session could not be created. "
                "Please refresh the page and try again."
            )

        return hashlib.sha256(
            session_key.encode("utf-8")
        ).hexdigest()

    except AssistantError:
        raise

    except Exception as exc:
        logger.exception(
            "Failed to generate the guest AI session identifier."
        )

        raise AssistantConfigurationError(
            "Your guest session could not be verified. "
            "Please refresh the page and try again."
        ) from exc


# ============================================================
# USER / AGENT HELPERS
# ============================================================

def _get_agent_type(user):
    """
    Identify the assistant type for the current visitor.

    Guests:
        guest

    Authenticated users:
        customer, vendor or rider

    Unsupported or inactive accounts:
        PermissionDenied
    """

    if is_guest_user(user):
        return GUEST_AGENT_TYPE

    if not getattr(user, "is_authenticated", False):
        return GUEST_AGENT_TYPE

    if not getattr(user, "is_active", False):
        raise PermissionDenied(
            "Your account is not active."
        )

    agent_type = get_agent_type_for_user(user)
    agent_type = normalise_agent_type(agent_type)

    if agent_type is None:
        raise PermissionDenied(
            "Your account does not have an available AI assistant."
        )

    agent_type = agent_type.lower()

    if agent_type not in {
        "customer",
        "vendor",
        "rider",
    }:
        raise PermissionDenied(
            "Your account does not have an available AI assistant."
        )

    return agent_type


def _get_user_agent(user):
    """
    Return the role-specific agent class.

    Guest assistants are handled separately by the service layer.
    """

    if is_guest_user(user):
        return None

    agent_type = _get_agent_type(user)

    return AGENT_REGISTRY.get(
        agent_type.upper()
    )


def _validate_conversation_agent(conversation, expected_agent):
    """
    Ensure a conversation belongs to the expected AI agent.
    """

    if conversation is None:
        raise PermissionDenied(
            "The requested conversation is unavailable."
        )

    actual_agent = normalise_agent_type(
        getattr(conversation, "agent_type", None)
    )

    expected_agent = normalise_agent_type(
        expected_agent
    )

    if actual_agent is None or expected_agent is None:
        raise PermissionDenied(
            "The requested conversation has an invalid assistant type."
        )

    if actual_agent != expected_agent:
        raise PermissionDenied(
            "This conversation does not belong to your assistant."
        )

    return conversation


# ============================================================
# CONVERSATION OWNERSHIP / QUERY HELPERS
# ============================================================

def _get_visible_conversations(
    request,
    include_archived=False,
):
    """
    Retrieve conversations visible to the current visitor.

    Guests:
        Filter by their server-generated session hash.

    Authenticated users:
        Use the service-layer ownership-filtered queryset.
    """

    user = request.user

    if is_guest_user(user):
        guest_hash = _get_guest_session_hash(request)

        if not guest_hash:
            return Conversation.objects.none()

        queryset = Conversation.objects.filter(
            user__isnull=True,
            guest_session_hash=guest_hash,
            agent_type__iexact=GUEST_AGENT_TYPE,
        )

        if not include_archived:
            queryset = queryset.filter(
                is_archived=False
            )

        return queryset.order_by(
            "-last_message_at",
            "-created_at",
        )

    return get_user_conversations(
        user=user,
        include_archived=include_archived,
    )


def _get_owned_conversation(
    request,
    conversation_id,
    expected_agent,
):
    """
    Retrieve one conversation and verify ownership and agent type.

    The service layer enforces ownership.
    The view performs an additional agent-type check.
    """

    conversation = get_user_conversation(
        user=request.user,
        conversation_id=conversation_id,
        request=request,
    )

    return _validate_conversation_agent(
        conversation,
        expected_agent,
    )


# ============================================================
# RESPONSE HELPERS
# ============================================================

def _error_response(message, status=400, details=None):
    """
    Return a consistent private JSON error response.

    Internal exception details must never be exposed to the browser.
    """

    payload = {
        "success": False,
        "error": message,
    }

    if details is not None:
        payload["details"] = details

    response = JsonResponse(
        payload,
        status=status,
    )

    response["Cache-Control"] = "no-store, private"
    response["Pragma"] = "no-cache"

    return response


def _success_response(data, status=200):
    """
    Return a consistent private JSON success response.
    """

    payload = {
        "success": True,
    }

    payload.update(data)

    response = JsonResponse(
        payload,
        status=status,
    )

    response["Cache-Control"] = "no-store, private"
    response["Pragma"] = "no-cache"

    return response


def _serialize_conversation(conversation):
    """
    Convert a conversation into JSON-safe data.
    """

    return {
        "id": str(conversation.pk),
        "title": conversation.title,
        "agent_type": conversation.agent_type,
        "is_archived": conversation.is_archived,
        "created_at": (
            conversation.created_at.isoformat()
            if conversation.created_at
            else None
        ),
        "updated_at": (
            conversation.updated_at.isoformat()
            if conversation.updated_at
            else None
        ),
        "last_message_at": (
            conversation.last_message_at.isoformat()
            if conversation.last_message_at
            else None
        ),
    }


def _serialize_message(message):
    """
    Convert an AI message into JSON-safe data.
    """

    return {
        "id": str(message.pk),
        "sender_type": message.sender_type,
        "content": message.content,
        "metadata": message.metadata or {},
        "created_at": (
            message.created_at.isoformat()
            if message.created_at
            else None
        ),
    }


# ============================================================
# SERVICE EXCEPTION HANDLING
# ============================================================

def _handle_service_exception(exc):
    """
    Convert expected service exceptions into safe JSON responses.

    Important:
    Full exception tracebacks are written to the Django terminal.
    Private implementation details are not returned to the browser.
    """

    if isinstance(exc, AssistantValidationError):
        logger.info(
            "AI assistant validation error: %s",
            exc,
        )

        return _error_response(
            str(exc),
            400,
        )

    if isinstance(exc, AssistantAccessError):
        logger.warning(
            "AI assistant access denied: %s",
            exc,
        )

        return _error_response(
            str(exc),
            403,
        )

    if isinstance(exc, AssistantProposalError):
        logger.warning(
            "AI assistant proposal error: %s",
            exc,
        )

        return _error_response(
            str(exc),
            400,
        )

    if isinstance(exc, AssistantToolError):
        logger.exception(
            "AI assistant tool execution failed."
        )

        return _error_response(
            "The assistant could not complete the requested operation. "
            "Please try again.",
            400,
        )

    if isinstance(exc, AssistantGenerationError):
        # This is important for diagnosing the current 503 problem.
        # The complete traceback is written to the terminal.
        logger.exception(
            "FLAMORA AI response generation failed."
        )

        return _error_response(
            "The AI assistant could not generate a response. "
            "Please try again.",
            503,
        )

    if isinstance(exc, AssistantConfigurationError):
        logger.exception(
            "FLAMORA AI configuration error."
        )

        return _error_response(
            "The AI assistant is temporarily unavailable.",
            503,
        )

    if isinstance(exc, PermissionDenied):
        logger.warning(
            "AI assistant permission denied: %s",
            exc,
        )

        return _error_response(
            "You are not authorised to perform this action.",
            403,
        )

    if isinstance(exc, AssistantError):
        logger.exception(
            "Unexpected AI assistant service error."
        )

        return _error_response(
            "The AI assistant encountered an error. "
            "Please try again.",
            500,
        )

    logger.exception(
        "Unhandled AI assistant exception."
    )

    return _error_response(
        "Something went wrong. Please try again.",
        500,
    )


# ============================================================
# MAIN CHAT PAGE
# ============================================================

@ensure_csrf_cookie
@require_GET
def chat(request):
    """
    Display the AI assistant interface.

    Guests receive the public assistant.
    Authenticated customers, vendors and riders receive
    their respective role-specific assistants.

    Admin and unsupported accounts are denied access.
    """

    try:
        agent_type = _get_agent_type(request.user)

        conversations = _get_visible_conversations(
            request=request,
            include_archived=False,
        )

        context = {
            "agent_type": agent_type,
            "conversations": conversations,
            "chat_form": AssistantChatForm(),
            "is_guest": is_guest_user(request.user),
            "is_authenticated": request.user.is_authenticated,
            "agent_class": _get_user_agent(request.user),
        }

        return render(
            request,
            "chat.html",
            context,
        )

    except PermissionDenied:
        logger.warning(
            "AI chat page access denied for user ID %s.",
            getattr(request.user, "pk", None),
        )

        return render(
            request,
            "chat.html",
            {
                "agent_type": None,
                "conversations": [],
                "chat_form": AssistantChatForm(),
                "is_guest": is_guest_user(request.user),
                "is_authenticated": request.user.is_authenticated,
                "agent_class": None,
                "page_error": (
                    "Your account does not have access to "
                    "the AI assistant."
                ),
            },
            status=403,
        )

    except AssistantError as exc:
        logger.exception(
            "Failed to load the FLAMORA AI chat page."
        )

        return render(
            request,
            "chat.html",
            {
                "agent_type": None,
                "conversations": [],
                "chat_form": AssistantChatForm(),
                "is_guest": is_guest_user(request.user),
                "is_authenticated": request.user.is_authenticated,
                "agent_class": None,
                "page_error": (
                    "The AI assistant is temporarily unavailable."
                ),
            },
            status=503,
        )

    except Exception:
        logger.exception(
            "Unexpected error while loading the FLAMORA AI chat page."
        )

        return render(
            request,
            "chat.html",
            {
                "agent_type": None,
                "conversations": [],
                "chat_form": AssistantChatForm(),
                "is_guest": is_guest_user(request.user),
                "is_authenticated": request.user.is_authenticated,
                "agent_class": None,
                "page_error": (
                    "The AI assistant could not be loaded. "
                    "Please try again."
                ),
            },
            status=503,
        )


# ============================================================
# SEND CHAT MESSAGE
# ============================================================

@require_POST
def send_chat_message(request):
    """
    Receive a message and send it to the correct AI assistant.

    All AI generation, tool execution, permissions and mutation
    proposal handling are delegated to the service layer.

    This view never executes business mutations.
    """

    try:
        agent_type = _get_agent_type(request.user)

        form = AssistantChatForm(request.POST)

        if not form.is_valid():
            return _error_response(
                "Please check your message and try again.",
                400,
                details=form.errors.get_json_data(),
            )

        message = form.cleaned_data["message"]

        conversation_id = form.cleaned_data.get(
            "conversation_id"
        )

        result = send_message(
            user=request.user,
            message=message,
            conversation_id=conversation_id,
            request=request,
        )

        if not isinstance(result, dict):
            logger.error(
                "AI service returned an invalid response type: %s",
                type(result).__name__,
            )

            return _error_response(
                "The assistant returned an invalid response. "
                "Please try again.",
                500,
            )

        required_fields = {
            "conversation",
            "user_message",
            "assistant_message",
            "response",
            "agent_type",
        }

        missing_fields = required_fields.difference(
            result.keys()
        )

        if missing_fields:
            logger.error(
                "AI service response is missing required fields: %s",
                sorted(missing_fields),
            )

            return _error_response(
                "The assistant could not process your request.",
                500,
            )

        result_agent = normalise_agent_type(
            result.get("agent_type")
        )

        expected_agent = normalise_agent_type(
            agent_type
        )

        if result_agent != expected_agent:
            logger.error(
                "AI agent mismatch. Expected %s but received %s.",
                expected_agent,
                result_agent,
            )

            return _error_response(
                "The assistant could not process your request.",
                500,
            )

        conversation = result["conversation"]

        _validate_conversation_agent(
            conversation,
            agent_type,
        )

        response_text = result.get("response")

        if not isinstance(response_text, str):
            logger.error(
                "AI service returned a non-string response."
            )

            return _error_response(
                "The assistant returned an invalid response.",
                500,
            )

        actions = result.get("actions", [])

        if not isinstance(actions, list):
            logger.warning(
                "AI service returned invalid action metadata."
            )
            actions = []

        return _success_response(
            {
                "conversation": _serialize_conversation(
                    conversation
                ),
                "user_message": _serialize_message(
                    result["user_message"]
                ),
                "assistant_message": _serialize_message(
                    result["assistant_message"]
                ),
                "response": response_text,
                "agent_type": result_agent,
                "actions": actions,
                "has_pending_actions": bool(
                    result.get("has_pending_actions", False)
                ),
            }
        )

    except (
        AssistantError,
        PermissionDenied,
    ) as exc:
        return _handle_service_exception(exc)

    except Exception:
        logger.exception(
            "Unexpected error while processing an AI chat message."
        )

        return _error_response(
            "The assistant could not process your message. "
            "Please try again.",
            500,
        )


# ============================================================
# CONVERSATION LIST / HISTORY
# ============================================================

@require_GET
def conversation_history(request):
    """
    Return conversations belonging to the current visitor.

    Guests:
        Only their current session's conversations.

    Authenticated users:
        Only their own account's conversations.

    Archived conversations can optionally be included using:

        ?include_archived=true
    """

    try:
        _get_agent_type(request.user)

        include_archived = (
            request.GET.get("include_archived", "").lower()
            in TRUE_VALUES
        )

        conversations = _get_visible_conversations(
            request=request,
            include_archived=include_archived,
        )

        return _success_response(
            {
                "conversations": [
                    _serialize_conversation(conversation)
                    for conversation in conversations
                ],
            }
        )

    except (
        AssistantError,
        PermissionDenied,
    ) as exc:
        return _handle_service_exception(exc)

    except Exception:
        logger.exception(
            "Failed to retrieve AI conversation history."
        )

        return _error_response(
            "Conversation history could not be loaded.",
            500,
        )


# ============================================================
# OPEN A SINGLE CONVERSATION
# ============================================================

@require_GET
def conversation_detail(request, conversation_id):
    """
    Retrieve a conversation and its messages.

    The service layer verifies ownership before returning
    any conversation data or messages.
    """

    try:
        agent_type = _get_agent_type(request.user)

        conversation = _get_owned_conversation(
            request=request,
            conversation_id=conversation_id,
            expected_agent=agent_type,
        )

        if conversation.is_archived:
            return _error_response(
                "This conversation has been archived.",
                404,
            )

        result = get_conversation_messages(
            user=request.user,
            conversation_id=conversation_id,
            request=request,
        )

        if not isinstance(result, dict):
            logger.error(
                "Conversation service returned an invalid response."
            )

            return _error_response(
                "The conversation could not be loaded.",
                500,
            )

        result_conversation = result.get("conversation")

        _validate_conversation_agent(
            result_conversation,
            agent_type,
        )

        messages = result.get("messages", [])

        return _success_response(
            {
                "conversation": _serialize_conversation(
                    result_conversation
                ),
                "messages": [
                    _serialize_message(message)
                    for message in messages
                ],
            }
        )

    except (
        AssistantError,
        PermissionDenied,
    ) as exc:
        return _handle_service_exception(exc)

    except Exception:
        logger.exception(
            "Failed to retrieve an AI conversation."
        )

        return _error_response(
            "The conversation could not be loaded.",
            500,
        )


# ============================================================
# RENAME CONVERSATION
# ============================================================

@require_POST
def rename_chat_conversation(request, conversation_id):
    """
    Rename a conversation belonging to the current owner.

    Guests can rename their own session conversations.
    Authenticated users can rename their own conversations.
    """

    try:
        agent_type = _get_agent_type(request.user)

        form = ConversationRenameForm(request.POST)

        if not form.is_valid():
            return _error_response(
                "Please provide a valid conversation title.",
                400,
                details=form.errors.get_json_data(),
            )

        _get_owned_conversation(
            request=request,
            conversation_id=conversation_id,
            expected_agent=agent_type,
        )

        conversation = rename_conversation(
            user=request.user,
            conversation_id=conversation_id,
            title=form.cleaned_data["title"],
            request=request,
        )

        _validate_conversation_agent(
            conversation,
            agent_type,
        )

        return _success_response(
            {
                "message": "Conversation renamed successfully.",
                "conversation": _serialize_conversation(
                    conversation
                ),
            }
        )

    except (
        AssistantError,
        PermissionDenied,
    ) as exc:
        return _handle_service_exception(exc)

    except Exception:
        logger.exception(
            "Failed to rename an AI conversation."
        )

        return _error_response(
            "The conversation could not be renamed.",
            500,
        )


# ============================================================
# ARCHIVE CONVERSATION
# ============================================================

@require_POST
def archive_chat_conversation(request, conversation_id):
    """
    Archive a conversation belonging to the current owner.

    Archiving does not delete the conversation or its messages.
    """

    try:
        agent_type = _get_agent_type(request.user)

        _get_owned_conversation(
            request=request,
            conversation_id=conversation_id,
            expected_agent=agent_type,
        )

        conversation = archive_conversation(
            user=request.user,
            conversation_id=conversation_id,
            request=request,
        )

        _validate_conversation_agent(
            conversation,
            agent_type,
        )

        return _success_response(
            {
                "message": "Conversation archived successfully.",
                "conversation": _serialize_conversation(
                    conversation
                ),
            }
        )

    except (
        AssistantError,
        PermissionDenied,
    ) as exc:
        return _handle_service_exception(exc)

    except Exception:
        logger.exception(
            "Failed to archive an AI conversation."
        )

        return _error_response(
            "The conversation could not be archived.",
            500,
        )
