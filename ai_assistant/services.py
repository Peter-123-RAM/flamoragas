
"""
GASLINK / FLAMORA AI Assistant
AI Assistant Services

Responsibilities:
- Manage authenticated and guest conversations.
- Delegate access control to ai_assistant.permissions.
- Build role-specific prompts and conversation history.
- Execute authorized read-only tools through the central registry.
- Convert business mutations into approval proposals.
- Never execute business mutations directly.
- Persist user and assistant messages.
- Keep guest users restricted to text-only interactions.
- Validate product data before creating proposals.
- Resolve categories and riders through registry validation.

Security:
- Guests cannot access authenticated business records.
- Guest conversations are restricted to their originating session.
- Authenticated users can only access their own conversations.
- All read-only tools execute through the central registry.
- Mutations require validation and explicit approval.
- Invalid mutation arguments are never used as a fallback.
"""

import hashlib
import json
import logging
import math
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from .gemini import (
    generate_response,
    generate_response_with_tools,
    GeminiConfigurationError,
    GeminiServiceError,
    GeminiToolError,
)
from .models import Conversation, Message
from .permissions import (
    get_agent_type_for_user,
    require_authenticated_user,
    require_guest_or_authenticated_user,
    require_agent_access,
    require_conversation_access,
    is_guest_user,
)
from .prompts import get_system_prompt
from .actions.registry import (
    get_function_declarations,
    get_registered_action_definition,
    execute_registered_tool,
    get_mutation_definition,
    validate_mutation_arguments,
)
from .actions.approvals import propose_action

logger = logging.getLogger(__name__)

# ============================================================
# CONFIGURATION
# ============================================================

MAX_MESSAGE_LENGTH = 5000
MAX_HISTORY_MESSAGES = 12
MAX_HISTORY_CHARACTERS = 18000
MAX_OUTPUT_TOKENS = 1200
DEFAULT_TEMPERATURE = 0.3

GUEST_AGENT_TYPE = "guest"
PROPOSAL_EXPIRY_MINUTES = 10
MAX_TOOL_ROUNDS = 5

VALID_READ_MODES = {"READ_ONLY", "READ", "QUERY"}
VALID_MUTATION_MODES = {"WRITE", "MUTATION", "ACTION"}

# ============================================================
# CUSTOM EXCEPTIONS
# ============================================================

class AssistantError(Exception):
    """Base exception for assistant service errors."""

class AssistantValidationError(AssistantError):
    """Raised when an assistant request is invalid."""

class AssistantAccessError(AssistantError):
    """Raised when a user cannot access a resource."""

class AssistantConfigurationError(AssistantError):
    """Raised when the assistant is not correctly configured."""

class AssistantGenerationError(AssistantError):
    """Raised when AI response generation fails."""

class AssistantToolError(AssistantError):
    """Raised when a registered AI tool fails."""

class AssistantProposalError(AssistantError):
    """Raised when a business action proposal cannot be created."""

# Backward compatibility for existing views.
AssistantServiceError = AssistantError

# ============================================================
# GENERAL HELPERS
# ============================================================

def _get_setting(name, default=None):
    """Safely retrieve a Django setting."""
    return getattr(settings, name, default)

def _validate_ai_enabled():
    """Ensure the assistant is enabled."""
    if not _get_setting("AI_ASSISTANT_ENABLED", True):
        raise AssistantConfigurationError(
            "The AI assistant is currently unavailable."
        )

def _clean_text(value, field_name="Message"):
    """Normalize and validate text."""
    if value is None:
        raise AssistantValidationError(
            f"{field_name} cannot be empty."
        )

    value = str(value).strip()

    if not value:
        raise AssistantValidationError(
            f"{field_name} cannot be empty."
        )

    return value

def _validate_message(message):
    """Validate an incoming user message."""
    message = _clean_text(message, "Message")

    if len(message) > MAX_MESSAGE_LENGTH:
        raise AssistantValidationError(
            f"Your message cannot exceed {MAX_MESSAGE_LENGTH} characters."
        )

    return message

def _json_safe_value(value):
    """
    Convert common Python and Django values into JSON-compatible data.

    Model instances become primary keys.
    Decimal values become strings.
    Date/time values become ISO strings.
    Dictionaries and collections are converted recursively.
    """

    if value is None:
        return None

    if isinstance(value, bool):
        return value

    if isinstance(value, str):
        return value

    if isinstance(value, int):
        return value

    if isinstance(value, float):
        if not math.isfinite(value):
            return str(value)
        return value

    if isinstance(value, Decimal):
        return str(value)

    if isinstance(value, dict):
        return {
            str(key): _json_safe_value(item)
            for key, item in value.items()
        }

    if isinstance(value, (list, tuple, set)):
        return [
            _json_safe_value(item)
            for item in value
        ]

    if hasattr(value, "pk"):
        return value.pk

    if hasattr(value, "isoformat"):
        try:
            return value.isoformat()
        except (TypeError, ValueError):
            pass

    if hasattr(value, "all") and callable(value.all):
        try:
            return [
                _json_safe_value(item)
                for item in value.all()
            ]
        except Exception:
            logger.debug(
                "Could not serialize a Django related manager.",
                exc_info=True,
            )

    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return str(value)

def _safe_json(value):
    """Return JSON-compatible data or raise a controlled error."""
    converted = _json_safe_value(value)

    try:
        json.dumps(converted, allow_nan=False)
        return converted
    except (TypeError, ValueError) as exc:
        logger.exception(
            "Could not convert assistant data into JSON-compatible values."
        )
        raise AssistantValidationError(
            "The assistant generated data that could not be saved."
        ) from exc

def _get_guest_session_hash(request=None):
    """
    Generate a SHA-256 hash for a guest session.

    The original session key is never stored in the conversation.
    """

    if request is None:
        return None

    session = getattr(request, "session", None)

    if session is None:
        return None

    session_key = getattr(session, "session_key", None)

    if not session_key:
        try:
            session.create()
            session_key = getattr(session, "session_key", None)
        except Exception:
            logger.exception("Could not create a guest session.")
            return None

    if not session_key:
        return None

    return hashlib.sha256(
        session_key.encode("utf-8")
    ).hexdigest()

def _get_user_agent_type(user):
    """Resolve the assistant type for the current user."""

    if is_guest_user(user):
        return GUEST_AGENT_TYPE

    agent_type = get_agent_type_for_user(user)

    if not agent_type:
        raise AssistantAccessError(
            "Your account does not have an available assistant."
        )

    return str(agent_type).strip().lower()

def _require_user_access(user, agent_type=None):
    """
    Central service-level entry point for authenticated access checks.

    Actual role and account permission decisions remain in permissions.py.
    """

    require_authenticated_user(user)

    if not getattr(user, "is_active", False):
        raise PermissionDenied("Your account is inactive.")

    if agent_type:
        require_agent_access(user, agent_type)

    return True

# ============================================================
# CONVERSATION OWNERSHIP
# ============================================================

def _validate_conversation_owner(user, conversation, request=None):
    """Verify that a conversation belongs to the current user/session."""

    if conversation is None:
        raise AssistantValidationError(
            "Conversation could not be found."
        )

    if is_guest_user(user):
        if conversation.user_id is not None:
            raise AssistantAccessError(
                "You cannot access this conversation."
            )

        current_hash = _get_guest_session_hash(request)

        if not current_hash:
            raise AssistantAccessError(
                "A valid guest session is required."
            )

        if conversation.guest_session_hash != current_hash:
            raise AssistantAccessError(
                "You cannot access another guest session's conversation."
            )

        if conversation.agent_type != GUEST_AGENT_TYPE:
            raise AssistantAccessError(
                "Guest conversations must use the guest assistant."
            )

        return True

    if conversation.user_id != user.id:
        raise AssistantAccessError(
            "You cannot access another user's conversation."
        )

    return True

# ============================================================
# CONVERSATION MANAGEMENT
# ============================================================

def create_conversation(
    user,
    agent_type=None,
    title=None,
    request=None,
):
    """Create an authenticated or guest conversation."""

    require_guest_or_authenticated_user(user)
    _validate_ai_enabled()

    if agent_type is None:
        agent_type = _get_user_agent_type(user)

    agent_type = str(agent_type).strip().lower()

    if not agent_type:
        raise AssistantValidationError(
            "A valid assistant type is required."
        )

    if is_guest_user(user):
        if agent_type != GUEST_AGENT_TYPE:
            raise AssistantAccessError(
                "Guest users can only use the guest assistant."
            )
    else:
        _require_user_access(user, agent_type)

    if title:
        title = str(title).strip()[:150]

    conversation_data = {
        "agent_type": agent_type,
        "title": title or "New conversation",
    }

    if is_guest_user(user):
        guest_hash = _get_guest_session_hash(request)

        if not guest_hash:
            raise AssistantAccessError(
                "A valid guest session is required."
            )

        conversation_data.update({
            "user": None,
            "guest_session_hash": guest_hash,
        })
    else:
        conversation_data.update({
            "user": user,
            "guest_session_hash": None,
        })

    return Conversation.objects.create(**conversation_data)

def get_user_conversations(user, include_archived=False):
    """Retrieve conversations belonging to the authenticated user."""

    require_guest_or_authenticated_user(user)

    if is_guest_user(user):
        return Conversation.objects.none()

    _require_user_access(user)

    queryset = Conversation.objects.filter(user=user)

    if not include_archived:
        queryset = queryset.filter(is_archived=False)

    return queryset.order_by(
        "-last_message_at",
        "-created_at",
    )

def get_user_conversation(user, conversation_id, request=None):
    """Retrieve a conversation after verifying ownership."""

    require_guest_or_authenticated_user(user)

    try:
        conversation = Conversation.objects.get(id=conversation_id)
    except (
        Conversation.DoesNotExist,
        ValueError,
        TypeError,
    ):
        raise AssistantValidationError(
            "Conversation could not be found."
        )

    _validate_conversation_owner(
        user=user,
        conversation=conversation,
        request=request,
    )

    if not is_guest_user(user):
        _require_user_access(user, conversation.agent_type)
        require_conversation_access(user, conversation)

    return conversation

def archive_conversation(user, conversation_id, request=None):
    """Archive a conversation belonging to the current user."""

    conversation = get_user_conversation(
        user=user,
        conversation_id=conversation_id,
        request=request,
    )

    conversation.is_archived = True
    conversation.save(
        update_fields=["is_archived", "updated_at"]
    )

    return conversation

def rename_conversation(
    user,
    conversation_id,
    title,
    request=None,
):
    """Rename a conversation belonging to the current user."""

    conversation = get_user_conversation(
        user=user,
        conversation_id=conversation_id,
        request=request,
    )

    title = _clean_text(title, "Conversation title")

    if len(title) > 150:
        raise AssistantValidationError(
            "Conversation titles cannot exceed 150 characters."
        )

    conversation.title = title
    conversation.save(
        update_fields=["title", "updated_at"]
    )

    return conversation

# ============================================================
# CONVERSATION HISTORY
# ============================================================

def get_conversation_history(
    conversation,
    limit=None,
    max_chars=None,
):
    """Retrieve recent messages in Gemini-compatible format."""

    if conversation is None:
        raise AssistantValidationError(
            "A conversation is required."
        )

    limit = limit or MAX_HISTORY_MESSAGES
    max_chars = max_chars or MAX_HISTORY_CHARACTERS

    messages = Message.objects.filter(
        conversation=conversation
    ).order_by("-created_at", "-id")[:limit]

    messages = list(reversed(messages))

    history = []
    total_characters = 0

    for message in messages:
        sender = str(
            getattr(message, "sender_type", "")
        ).upper()

        if sender == "USER":
            role = "user"
        elif sender == "ASSISTANT":
            role = "model"
        else:
            continue

        content = str(message.content or "").strip()

        if not content:
            continue

        message_length = len(content)

        if total_characters + message_length > max_chars:
            continue

        history.append({
            "role": role,
            "parts": [content],
        })

        total_characters += message_length

    return history

def build_gemini_prompt(history, current_message):
    """Build a text prompt from conversation history."""

    sections = []

    for item in history:
        role = item.get("role")
        parts = item.get("parts", [])

        content = " ".join(
            str(part) for part in parts
        ).strip()

        if not content:
            continue

        if role == "user":
            sections.append(f"Customer: {content}")
        elif role == "model":
            sections.append(f"Assistant: {content}")

    sections.append(f"Customer: {current_message}")
    sections.append("Assistant:")

    return "\n\n".join(sections)

def _remove_current_message_from_history(history):
    """Prevent the current message from being sent twice."""

    if not history:
        return history

    if history[-1].get("role") == "user":
        return history[:-1]

    return history

# ============================================================
# ROLE-SPECIFIC SYSTEM INSTRUCTIONS
# ============================================================

def _get_role_system_instruction(agent_type):
    """Retrieve and extend the role-specific system prompt."""

    system_instruction = get_system_prompt(agent_type)

    if not isinstance(system_instruction, str):
        system_instruction = str(system_instruction or "")

    if agent_type == "vendor":
        system_instruction += """

IMPORTANT VENDOR PRODUCT MANAGEMENT INSTRUCTIONS:

When a vendor wants to create a product:

1. Collect the product name, price, quantity, category,
   product type and preferred rider when applicable.

2. Never ask the vendor for database IDs.

3. Use the product setup lookup tool to resolve category names.

4. Use the product setup lookup tool to resolve rider names
   when the registered product workflow supports a rider.

5. If multiple categories or riders match, ask the vendor
   to choose the correct record.

6. If no matching category or active rider exists, explain
   that clearly. Never invent a record.

7. Collect the product description before proposing creation.

8. Collect cylinder size when required by the product type.

9. Use only database-backed records returned by authorized tools.

10. Before preparing a proposal, summarize the product name,
    category, product type, price, quantity, description,
    cylinder size where applicable, and other required fields.

11. Validate the product information before proposing it.

12. Do not create a product immediately.

13. A product creation request must become an approval proposal.

14. The vendor must explicitly confirm the proposal through
    the application's approval workflow before execution.

15. Never claim that a product has been created merely because
    a proposal has been prepared.

16. Do not assume a rider is permanently assigned to a vendor.
    Follow the existing product model and registry rules.

17. Never use invented IDs, names, categories, riders or records.

18. Do not ask the vendor for information that an authorized
    lookup tool can retrieve automatically.

19. If required information is missing, ask for it before
    preparing the proposal.

20. A proposal is not a completed product creation.
"""

    return system_instruction

# ============================================================
# RESPONSE TEXT EXTRACTION
# ============================================================

def _extract_response_text(response):
    """Safely extract text from a Gemini response."""

    if response is None:
        return ""

    if isinstance(response, str):
        return response.strip()

    if isinstance(response, dict):
        response_text = response.get("text", "")

        if isinstance(response_text, str):
            return response_text.strip()

    return str(response).strip()

# ============================================================
# TEXT-ONLY RESPONSE GENERATION
# ============================================================

def generate_assistant_response(
    agent_type,
    history,
    current_message,
):
    """Generate a normal text-only response."""

    _validate_ai_enabled()

    system_instruction = _get_role_system_instruction(agent_type)

    prompt = build_gemini_prompt(
        history,
        current_message,
    )

    try:
        response = generate_response(
            prompt=prompt,
            system_instruction=system_instruction,
            temperature=DEFAULT_TEMPERATURE,
            max_output_tokens=MAX_OUTPUT_TOKENS,
        )

        response_text = _extract_response_text(response)

        if not response_text:
            raise AssistantGenerationError(
                "The assistant returned an empty response."
            )

        return response_text

    except AssistantError:
        raise

    except (
        GeminiConfigurationError,
        GeminiServiceError,
        ValueError,
    ) as exc:
        logger.exception(
            "Gemini text response generation failed."
        )

        raise AssistantGenerationError(
            "The assistant could not generate a response. Please try again."
        ) from exc

# ============================================================
# READ-ONLY TOOL EXECUTION
# ============================================================

def _execute_read_only_tool(
    tool_name,
    arguments,
    user,
    agent_type,
):
    """
    Execute an authorized read-only tool through the central registry.

    This function never creates, updates or deletes business records.
    """

    if is_guest_user(user):
        raise PermissionDenied(
            "Guest users cannot access business tools."
        )

    _require_user_access(user, agent_type)

    if not isinstance(arguments, dict):
        raise AssistantToolError(
            "Invalid tool arguments."
        )

    try:
        definition = get_registered_action_definition(tool_name)

        if not definition:
            raise AssistantToolError(
                "The requested tool is not registered."
            )

        access_mode = str(
            definition.get("access_mode", "")
        ).upper()

        if access_mode not in VALID_READ_MODES:
            raise PermissionDenied(
                "This tool is not authorized for read-only execution."
            )

        result = execute_registered_tool(
            action_name=tool_name,
            arguments=arguments,
            user=user,
            agent_type=agent_type,
        )

        return _safe_json(result)

    except (PermissionDenied, AssistantToolError):
        raise

    except ValidationError as exc:
        logger.info(
            "Read-only tool validation failed: %s",
            tool_name,
            exc_info=True,
        )

        raise AssistantToolError(
            "The supplied search details were invalid."
        ) from exc

    except Exception as exc:
        logger.exception(
            "Read-only tool execution failed: %s",
            tool_name,
        )

        raise AssistantToolError(
            "I could not retrieve that information right now."
        ) from exc

# ============================================================
# PRODUCT PROPOSAL PREFLIGHT VALIDATION
# ============================================================

def _validate_product_proposal_form(user, payload):
    """
    Validate product data using the existing ProductForm.

    This does not save a product. It only validates and normalizes
    the data before an approval proposal is created.
    """

    if not isinstance(payload, dict):
        raise AssistantProposalError(
            "The product information is invalid."
        )

    try:
        from products.forms import ProductForm
        from products.views import get_approved_vendor

        vendor = get_approved_vendor(user)

        if vendor is None:
            raise AssistantProposalError(
                "Your approved vendor profile could not be found."
            )

        product_data = dict(payload)

        if "is_available" not in product_data:
            try:
                stock_quantity = int(
                    product_data.get("stock_quantity", 0)
                )
            except (TypeError, ValueError):
                stock_quantity = 0

            product_data["is_available"] = stock_quantity > 0

        form = ProductForm(
            data=product_data,
            vendor=vendor,
        )

        if not form.is_valid():
            errors = []

            for field, field_errors in form.errors.items():
                for error in field_errors:
                    if field == "__all__":
                        errors.append(str(error))
                    else:
                        field_label = (
                            form.fields[field].label
                            if field in form.fields
                            else field.replace("_", " ").title()
                        )

                        errors.append(
                            f"{field_label}: {error}"
                        )

            raise AssistantProposalError(
                "Please complete or correct the following product "
                "information before I prepare the proposal: "
                + " ".join(errors)
            )

        cleaned_data = dict(form.cleaned_data)

        # Images must be handled through a proper upload workflow.
        cleaned_data.pop("image", None)

        normalized_data = {}

        for key, value in cleaned_data.items():
            normalized_data[key] = _json_safe_value(value)

        return normalized_data

    except AssistantProposalError:
        raise

    except PermissionDenied:
        raise

    except ValidationError as exc:
        messages = getattr(exc, "messages", None)

        raise AssistantProposalError(
            "The product information is invalid: "
            + (
                " ".join(messages)
                if messages
                else str(exc)
            )
        ) from exc

    except Exception as exc:
        logger.exception(
            "Product proposal preflight validation failed."
        )

        raise AssistantProposalError(
            "I could not validate the product information. "
            "Please check the product details and try again."
        ) from exc

# ============================================================
# MUTATION PROPOSAL CREATION
# ============================================================

def _create_mutation_proposal(
    action_name,
    arguments,
    user,
    conversation,
    assistant_message=None,
    agent_type=None,
):
    """
    Validate a business mutation and create an approval proposal.

    IMPORTANT:
    This function does not execute the business mutation.
    """

    if is_guest_user(user):
        raise PermissionDenied(
            "Guest users cannot perform business operations."
        )

    if not agent_type:
        agent_type = _get_user_agent_type(user)

    _require_user_access(user, agent_type)

    if not isinstance(arguments, dict):
        raise AssistantProposalError(
            "The requested action contains invalid arguments."
        )

    if conversation is None:
        raise AssistantProposalError(
            "A valid conversation is required."
        )

    _validate_conversation_owner(
        user=user,
        conversation=conversation,
    )

    if conversation.agent_type != agent_type:
        raise PermissionDenied(
            "This assistant is not authorized for your account."
        )

    try:
        definition = get_mutation_definition(
            action_name=action_name,
            user=user,
            agent_type=agent_type,
        )

        if not definition:
            raise AssistantProposalError(
                "This business operation is not registered."
            )

        if not definition.get("requires_approval", True):
            raise AssistantProposalError(
                "This operation is not configured for the approval workflow."
            )

        # Registry validation is mandatory.
        # It is responsible for resolving database-backed records.
        validated_payload = validate_mutation_arguments(
            action_name=action_name,
            arguments=arguments,
            user=user,
        )

        if not isinstance(validated_payload, dict):
            raise AssistantProposalError(
                "The requested operation could not be validated."
            )

        if not validated_payload:
            raise AssistantProposalError(
                "The operation does not contain the required information."
            )

        if action_name == "create_product":
            validated_payload = _validate_product_proposal_form(
                user=user,
                payload=validated_payload,
            )

        validated_payload = _safe_json(validated_payload)

        description = (
            definition.get("description")
            or definition.get("display_name")
            or action_name.replace("_", " ").title()
        )

        # Proposal creation is atomic. No business handler is called here.
        with transaction.atomic():
            proposal = propose_action(
                user=user,
                conversation=conversation,
                action_name=action_name,
                description=description,
                payload=validated_payload,
                message=assistant_message,
                expires_in_minutes=PROPOSAL_EXPIRY_MINUTES,
            )

        return {
            "success": True,
            "status": "PROPOSED",
            "action_id": str(proposal.id),
            "action_name": proposal.action_name,
            "description": proposal.description,
            "expires_at": (
                proposal.expires_at.isoformat()
                if proposal.expires_at
                else None
            ),
            "requires_confirmation": True,
            "message": (
                "The operation has been prepared for your review. "
                "Please confirm it before it is carried out."
            ),
        }

    except (PermissionDenied, AssistantProposalError):
        raise

    except ValidationError as exc:
        logger.info(
            "Mutation validation rejected: %s",
            action_name,
            exc_info=True,
        )

        messages = getattr(exc, "messages", None)

        raise AssistantProposalError(
            " ".join(messages) if messages else str(exc)
        ) from exc

    except Exception as exc:
        logger.exception(
            "Mutation proposal creation failed: %s",
            action_name,
        )

        raise AssistantProposalError(
            "I could not prepare that operation. "
            "Please review the information and try again."
        ) from exc

# ============================================================
# GEMINI TOOL ROUTER
# ============================================================

def _execute_gemini_tool(
    tool_name,
    arguments,
    user,
    conversation,
    agent_type,
    assistant_message=None,
):
    """
    Route Gemini function calls.

    READ_ONLY:
        Execute through the central registry.

    MUTATION:
        Validate and create an approval proposal.

    No business mutation is executed here.
    """

    if not isinstance(arguments, dict):
        raise AssistantToolError(
            "The assistant generated invalid tool arguments."
        )

    if is_guest_user(user):
        raise PermissionDenied(
            "Guest users cannot execute business tools."
        )

    _require_user_access(user, agent_type)

    try:
        definition = get_registered_action_definition(tool_name)

        if not definition:
            raise AssistantToolError(
                "The requested operation is not registered."
            )

        access_mode = str(
            definition.get("access_mode", "")
        ).upper()

        if access_mode in VALID_READ_MODES:
            return _execute_read_only_tool(
                tool_name=tool_name,
                arguments=arguments,
                user=user,
                agent_type=agent_type,
            )

        if access_mode in VALID_MUTATION_MODES:
            return _create_mutation_proposal(
                action_name=tool_name,
                arguments=arguments,
                user=user,
                conversation=conversation,
                assistant_message=assistant_message,
                agent_type=agent_type,
            )

        raise PermissionDenied(
            "This operation does not have an authorized access mode."
        )

    except (
        PermissionDenied,
        AssistantToolError,
        AssistantProposalError,
    ):
        raise

    except Exception as exc:
        logger.exception(
            "Gemini tool routing failed: %s",
            tool_name,
        )

        raise AssistantToolError(
            "I could not complete that assistant operation."
        ) from exc

# ============================================================
# TOOL DECLARATIONS
# ============================================================

def _get_available_function_declarations(agent_type, user):
    """Return only the tool declarations permitted for this user."""

    try:
        declarations = get_function_declarations(
            agent_type=agent_type,
            user=user,
            include_mutations=True,
        )

        if not isinstance(declarations, list):
            raise AssistantConfigurationError(
                "The assistant tool declarations are invalid."
            )

        return declarations

    except AssistantConfigurationError:
        raise

    except PermissionDenied:
        raise

    except Exception as exc:
        logger.exception(
            "Could not load assistant tool declarations."
        )

        raise AssistantConfigurationError(
            "The assistant tools could not be loaded."
        ) from exc

# ============================================================
# ROLE-AWARE RESPONSE GENERATION
# ============================================================

def _generate_role_aware_response(
    user,
    conversation,
    history,
    current_message,
    agent_type,
    assistant_message=None,
):
    """
    Generate a role-specific response.

    Guests:
        Text-only responses.

    Authenticated users:
        Only registry-approved tools for their role.
    """

    if is_guest_user(user):
        return {
            "text": generate_assistant_response(
                agent_type=GUEST_AGENT_TYPE,
                history=history,
                current_message=current_message,
            ),
            "tool_calls": [],
        }

    _require_user_access(user, agent_type)

    system_instruction = _get_role_system_instruction(agent_type)

    prompt = build_gemini_prompt(
        history,
        current_message,
    )

    declarations = _get_available_function_declarations(
        agent_type=agent_type,
        user=user,
    )

    if not declarations:
        return {
            "text": generate_assistant_response(
                agent_type=agent_type,
                history=history,
                current_message=current_message,
            ),
            "tool_calls": [],
        }

    def tool_executor(tool_name, arguments):
        return _execute_gemini_tool(
            tool_name=tool_name,
            arguments=arguments,
            user=user,
            conversation=conversation,
            agent_type=agent_type,
            assistant_message=assistant_message,
        )

    try:
        result = generate_response_with_tools(
            prompt=prompt,
            function_declarations=declarations,
            tool_executor=tool_executor,
            system_instruction=system_instruction,
            temperature=DEFAULT_TEMPERATURE,
            max_output_tokens=MAX_OUTPUT_TOKENS,
            max_tool_rounds=MAX_TOOL_ROUNDS,
        )

        if not isinstance(result, dict):
            raise AssistantGenerationError(
                "The assistant returned an invalid response."
            )

        response_text = _extract_response_text(result)

        if not response_text:
            response_text = (
                "I have processed your request. "
                "Please review any pending action proposal."
            )

        tool_calls = result.get("tool_calls", [])

        if not isinstance(tool_calls, list):
            tool_calls = []

        return {
            "text": response_text,
            "tool_calls": tool_calls,
        }

    except PermissionDenied:
        raise

    except AssistantError:
        raise

    except (
        GeminiConfigurationError,
        GeminiServiceError,
        GeminiToolError,
        ValueError,
    ) as exc:
        logger.exception(
            "Role-aware assistant generation failed."
        )

        raise AssistantGenerationError(
            "I could not process your request right now. Please try again."
        ) from exc

# ============================================================
# MESSAGE PERSISTENCE
# ============================================================

def _save_message(
    conversation,
    sender_type,
    content,
    metadata=None,
):
    """Persist a conversation message."""

    content = str(content or "").strip()

    if not content:
        content = " "

    return Message.objects.create(
        conversation=conversation,
        sender_type=sender_type,
        content=content,
        metadata=_safe_json(metadata or {}),
    )

def _update_conversation_activity(conversation):
    """Update the conversation activity timestamp."""

    conversation.last_message_at = timezone.now()

    conversation.save(
        update_fields=[
            "last_message_at",
            "updated_at",
        ]
    )

def _build_action_metadata(tool_calls):
    """Extract proposal metadata without executing or confirming actions."""

    actions = []

    for call in tool_calls:
        if not isinstance(call, dict):
            continue

        name = call.get("name")
        result = call.get("result")

        if not isinstance(result, dict):
            continue

        if result.get("status") != "PROPOSED":
            continue

        actions.append({
            "action_id": result.get("action_id"),
            "action_name": result.get("action_name") or name,
            "description": result.get("description"),
            "status": "PROPOSED",
            "requires_confirmation": True,
            "expires_at": result.get("expires_at"),
        })

    return actions

# ============================================================
# MAIN MESSAGE SERVICE
# ============================================================

def send_message(
    user,
    message,
    conversation_id=None,
    request=None,
):
    """
    Process a user message.

    Workflow:
    1. Validate the user and message.
    2. Resolve the assistant role.
    3. Retrieve or create the conversation.
    4. Persist the user's message.
    5. Load conversation history.
    6. Generate a role-aware response.
    7. Execute authorized read-only tools.
    8. Create approval proposals for mutations.
    9. Persist the assistant response and metadata.
    10. Return the result.

    Business mutations are never executed here.
    """

    _validate_ai_enabled()
    require_guest_or_authenticated_user(user)

    message = _validate_message(message)
    agent_type = _get_user_agent_type(user)

    if not is_guest_user(user):
        _require_user_access(user, agent_type)

    if conversation_id:
        conversation = get_user_conversation(
            user=user,
            conversation_id=conversation_id,
            request=request,
        )

        if conversation.is_archived:
            raise AssistantValidationError(
                "This conversation has been archived."
            )

        if conversation.agent_type != agent_type:
            raise AssistantAccessError(
                "This conversation belongs to a different assistant."
            )

    else:
        conversation = create_conversation(
            user=user,
            agent_type=agent_type,
            request=request,
        )

    # Persist the user message before calling Gemini.
    # Do not keep a database transaction open during API calls.
    with transaction.atomic():
        user_message = _save_message(
            conversation=conversation,
            sender_type="USER",
            content=message,
        )

        _update_conversation_activity(conversation)

    history = get_conversation_history(
        conversation=conversation,
        limit=MAX_HISTORY_MESSAGES,
        max_chars=MAX_HISTORY_CHARACTERS,
    )

    history = _remove_current_message_from_history(history)

    try:
        result = _generate_role_aware_response(
            user=user,
            conversation=conversation,
            history=history,
            current_message=message,
            agent_type=agent_type,
            assistant_message=None,
        )

        response_text = _extract_response_text(
            result.get("text", "")
        )

        tool_calls = result.get("tool_calls", [])

        if not isinstance(tool_calls, list):
            tool_calls = []

        if not response_text:
            response_text = (
                "I could not generate a response. Please try again."
            )

        actions = _build_action_metadata(tool_calls)

        assistant_metadata = {
            "agent_type": agent_type,
            "tool_calls": _safe_json(tool_calls),
            "actions": _safe_json(actions),
            "has_pending_actions": bool(actions),
            "requires_confirmation": bool(actions),
        }

        with transaction.atomic():
            assistant_message = _save_message(
                conversation=conversation,
                sender_type="ASSISTANT",
                content=response_text,
                metadata=assistant_metadata,
            )

            _update_conversation_activity(conversation)

    except (
        AssistantError,
        PermissionDenied,
    ):
        raise

    except Exception as exc:
        logger.exception(
            "Unexpected assistant message processing failure."
        )

        raise AssistantGenerationError(
            "Something went wrong while generating your response."
        ) from exc

    return {
        "conversation": conversation,
        "user_message": user_message,
        "assistant_message": assistant_message,
        "response": response_text,
        "agent_type": agent_type,
        "created_at": assistant_message.created_at,
        "actions": actions,
        "has_pending_actions": bool(actions),
    }

# ============================================================
# RETRIEVE CONVERSATION MESSAGES
# ============================================================

def get_conversation_messages(
    user,
    conversation_id,
    request=None,
):
    """
    Retrieve messages belonging to a conversation.

    Ownership and access are checked before messages are returned.
    Guest requests must include their originating session.
    """

    conversation = get_user_conversation(
        user=user,
        conversation_id=conversation_id,
        request=request,
    )

    messages = Message.objects.filter(
        conversation=conversation
    ).order_by("created_at", "id")

    return {
        "conversation": conversation,
        "messages": messages,
        "agent_type": conversation.agent_type,
    }