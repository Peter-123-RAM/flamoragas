
"""
GASLINK / FLAMORA AI
Google Gemini Integration Service

Responsibilities:
- Validate Gemini configuration.
- Generate ordinary text responses.
- Support Gemini function calling.
- Send authorized function requests to Django services.
- Return Django tool results to Gemini.
- Keep model communication separate from business execution.

Security:
- Gemini never receives database access.
- Gemini never receives Django user objects.
- Gemini never receives Python handler references.
- Django controls all available function declarations.
- Django validates every function request.
- Business mutations are approval proposals, never direct executions.
- executor.py remains responsible for confirmed business mutations.
"""

import json
import logging
import math
from collections.abc import Mapping

from django.conf import settings

from google import genai
from google.genai import types


logger = logging.getLogger(__name__)


# ============================================================
# LIMITS
# ============================================================

MAX_PROMPT_LENGTH = 30000
MAX_SYSTEM_INSTRUCTION_LENGTH = 10000
MAX_FUNCTION_DECLARATIONS = 30
MAX_FUNCTION_NAME_LENGTH = 64
MAX_TOOL_ARGUMENTS_LENGTH = 20000
MAX_TOOL_CALLS_PER_REQUEST = 20
MAX_TOOL_ROUNDS = 10
MAX_OUTPUT_TOKENS = 8192


# ============================================================
# CUSTOM EXCEPTIONS
# ============================================================

class GeminiConfigurationError(Exception):
    """Raised when Gemini is not correctly configured."""


class GeminiServiceError(Exception):
    """Raised when Gemini cannot generate a response."""


class GeminiToolError(Exception):
    """Raised when Gemini function calling encounters an error."""


# ============================================================
# CONFIGURATION
# ============================================================

def _get_gemini_configuration():
    """
    Validate and return Gemini configuration.
    """

    if not getattr(settings, "AI_ASSISTANT_ENABLED", False):
        raise GeminiConfigurationError(
            "The GASLINK AI assistant is currently disabled."
        )

    api_key = getattr(settings, "GEMINI_API_KEY", "")

    if not isinstance(api_key, str):
        raise GeminiConfigurationError(
            "Gemini API key configuration is invalid."
        )

    api_key = api_key.strip()

    if not api_key:
        raise GeminiConfigurationError(
            "Gemini API key is not configured."
        )

    model = getattr(
        settings,
        "GEMINI_MODEL",
        "gemini-3.8-flash",
    )

    if not isinstance(model, str):
        raise GeminiConfigurationError(
            "Gemini model configuration is invalid."
        )

    model = model.strip()

    if not model:
        raise GeminiConfigurationError(
            "No Gemini model has been configured."
        )

    timeout_seconds = getattr(
        settings,
        "GEMINI_TIMEOUT_SECONDS",
        30,
    )

    if (
        isinstance(timeout_seconds, bool)
        or not isinstance(timeout_seconds, (int, float))
        or not math.isfinite(timeout_seconds)
        or timeout_seconds <= 0
    ):
        raise GeminiConfigurationError(
            "Gemini timeout configuration is invalid."
        )

    return {
        "api_key": api_key,
        "model": model,
        "timeout_seconds": timeout_seconds,
    }


# ============================================================
# INPUT VALIDATION
# ============================================================

def _validate_prompt(
    prompt,
    system_instruction=None,
    temperature=0.7,
    max_output_tokens=1024,
):
    """
    Validate common Gemini generation arguments.
    """

    if not isinstance(prompt, str):
        raise ValueError("Prompt must be a string.")

    prompt = prompt.strip()

    if not prompt:
        raise ValueError("Prompt cannot be empty.")

    if len(prompt) > MAX_PROMPT_LENGTH:
        raise ValueError(
            "Prompt is too long. Maximum length is 30,000 characters."
        )

    if system_instruction is not None:

        if not isinstance(system_instruction, str):
            raise ValueError(
                "System instruction must be a string."
            )

        system_instruction = system_instruction.strip()

        if len(system_instruction) > MAX_SYSTEM_INSTRUCTION_LENGTH:
            raise ValueError(
                "System instruction is too long."
            )

        if not system_instruction:
            system_instruction = None

    if (
        isinstance(temperature, bool)
        or not isinstance(temperature, (int, float))
        or not math.isfinite(temperature)
    ):
        raise ValueError("Temperature must be a finite number.")

    if not 0 <= temperature <= 2:
        raise ValueError(
            "Temperature must be between 0 and 2."
        )

    if (
        isinstance(max_output_tokens, bool)
        or not isinstance(max_output_tokens, int)
    ):
        raise ValueError(
            "Maximum output tokens must be an integer."
        )

    if not 1 <= max_output_tokens <= MAX_OUTPUT_TOKENS:
        raise ValueError(
            "Maximum output tokens must be between 1 and 8192."
        )

    return prompt, system_instruction


def _create_client(configuration):
    """
    Create a configured Gemini client.
    """

    http_options = types.HttpOptions(
        timeout=int(configuration["timeout_seconds"] * 1000),
    )

    return genai.Client(
        api_key=configuration["api_key"],
        http_options=http_options,
    )


# ============================================================
# RESPONSE EXTRACTION
# ============================================================

def _extract_response_text(response):
    """
    Safely extract text from a Gemini response.

    Some responses contain function calls without ordinary
    text. Accessing response.text directly can fail for
    certain SDK response structures.
    """

    if response is None:
        return ""

    try:
        text_value = getattr(response, "text", None)

        if isinstance(text_value, str) and text_value.strip():
            return text_value.strip()

    except Exception:
        pass

    extracted_parts = []

    try:
        candidates = getattr(response, "candidates", None) or []

        for candidate in candidates:

            content = getattr(candidate, "content", None)

            if content is None:
                continue

            for part in getattr(content, "parts", None) or []:

                part_text = getattr(part, "text", None)

                if isinstance(part_text, str) and part_text.strip():
                    extracted_parts.append(part_text.strip())

    except Exception:
        logger.warning(
            "Unable to extract text from Gemini response."
        )

    return "\n".join(extracted_parts).strip()


def _normalize_function_arguments(arguments):
    """
    Convert Gemini function arguments into a normal dictionary.

    Reject unsupported values rather than allowing arbitrary
    SDK objects to enter Django business services.
    """

    if arguments is None:
        return {}

    if isinstance(arguments, Mapping):
        normalized = dict(arguments)

    else:
        raise ValueError(
            "Function arguments must be a JSON object."
        )

    try:
        serialized = json.dumps(
            normalized,
            ensure_ascii=False,
            allow_nan=False,
        )

        if len(serialized.encode("utf-8")) > MAX_TOOL_ARGUMENTS_LENGTH:
            raise ValueError(
                "Function arguments exceed the permitted size."
            )

        # Round-trip to ensure the payload contains JSON primitives.
        normalized = json.loads(serialized)

    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(
            "Function arguments contain unsupported values."
        ) from exc

    if not isinstance(normalized, dict):
        raise ValueError(
            "Function arguments must be a JSON object."
        )

    return normalized


def _json_safe(value):
    """
    Convert a Django tool result into JSON-compatible data.

    This prevents SDK serialization errors when a handler
    returns Decimal, UUID, date or model-related values.
    """

    if value is None or isinstance(value, (str, bool, int)):
        return value

    if isinstance(value, float):
        if not math.isfinite(value):
            return str(value)

        return value

    if isinstance(value, Mapping):
        return {
            str(key): _json_safe(item)
            for key, item in value.items()
        }

    if isinstance(value, (list, tuple, set)):
        return [
            _json_safe(item)
            for item in value
        ]

    return str(value)


# ============================================================
# ORDINARY TEXT GENERATION
# ============================================================

def generate_response(
    prompt,
    system_instruction=None,
    temperature=0.7,
    max_output_tokens=1024,
):
    """
    Generate an ordinary text response from Gemini.

    This method preserves compatibility with existing
    text-based GASLINK AI services.
    """

    prompt, system_instruction = _validate_prompt(
        prompt,
        system_instruction,
        temperature,
        max_output_tokens,
    )

    configuration = _get_gemini_configuration()

    generation_config = types.GenerateContentConfig(
        temperature=temperature,
        max_output_tokens=max_output_tokens,
        system_instruction=system_instruction,
    )

    try:

        with _create_client(configuration) as client:

            response = client.models.generate_content(
                model=configuration["model"],
                contents=prompt,
                config=generation_config,
            )

        generated_text = _extract_response_text(response)

        if not generated_text:
            raise GeminiServiceError(
                "Gemini returned an empty response."
            )

        return generated_text

    except GeminiServiceError:
        raise

    except Exception as exc:

        logger.exception(
            "GASLINK Gemini text generation failed. Error type: %s",
            type(exc).__name__,
        )

        raise GeminiServiceError(
            "Unable to get a response from Gemini. "
            "Please try again shortly."
        ) from exc


# ============================================================
# FUNCTION DECLARATION VALIDATION
# ============================================================

def _build_function_declarations(function_declarations):
    """
    Convert trusted Django function declarations into
    Google Gemini function declarations.

    The declarations must originate from the Django registry.

    Python handlers and Django objects are never passed to Gemini.
    """

    if not isinstance(function_declarations, list):
        raise ValueError(
            "Function declarations must be a list."
        )

    if not function_declarations:
        return []

    if len(function_declarations) > MAX_FUNCTION_DECLARATIONS:
        raise ValueError(
            "Too many function declarations were supplied."
        )

    declarations = []
    registered_names = set()

    for item in function_declarations:

        if not isinstance(item, dict):
            raise ValueError(
                "Each function declaration must be a dictionary."
            )

        name = item.get("name")
        description = item.get("description")
        parameters = item.get("parameters")

        if not isinstance(name, str) or not name.strip():
            raise ValueError(
                "Every function must have a valid name."
            )

        name = name.strip()

        if len(name) > MAX_FUNCTION_NAME_LENGTH:
            raise ValueError(
                "Function names cannot exceed 64 characters."
            )

        if name in registered_names:
            raise ValueError(
                "Duplicate function declaration: %s" % name
            )

        if not isinstance(description, str) or not description.strip():
            raise ValueError(
                "Function descriptions are required."
            )

        if len(description) > 2000:
            raise ValueError(
                "Function descriptions are too long."
            )

        if not isinstance(parameters, dict):
            raise ValueError(
                "Function parameters must be a JSON schema dictionary."
            )

        if parameters.get("type") != "object":
            raise ValueError(
                "Function parameters must use an object schema."
            )

        # Ensure the schema is JSON-compatible.
        try:
            parameters = json.loads(
                json.dumps(
                    parameters,
                    ensure_ascii=False,
                    allow_nan=False,
                )
            )

        except (TypeError, ValueError) as exc:
            raise ValueError(
                "Function parameters contain an invalid schema."
            ) from exc

        registered_names.add(name)

        declarations.append(
            types.FunctionDeclaration(
                name=name,
                description=description.strip(),
                parameters_json_schema=parameters,
            )
        )

    return declarations


# ============================================================
# GEMINI FUNCTION CALL EXTRACTION
# ============================================================

def _extract_function_calls(model_content):
    """
    Extract function calls from a Gemini candidate content object.
    """

    function_calls = []

    if model_content is None:
        return function_calls

    for part in getattr(model_content, "parts", None) or []:

        function_call = getattr(
            part,
            "function_call",
            None,
        )

        if function_call is not None:
            function_calls.append(function_call)

    return function_calls


# ============================================================
# FUNCTION CALLING
# ============================================================

def generate_response_with_tools(
    prompt,
    function_declarations,
    tool_executor,
    system_instruction=None,
    temperature=0.3,
    max_output_tokens=1200,
    max_tool_rounds=5,
):
    """
    Generate a Gemini response with Django-controlled function calling.

    Args:
        prompt:
            User message and conversation context.

        function_declarations:
            Trusted declarations from the Django registry.

        tool_executor:
            Django-controlled callback:

                tool_executor(function_name, arguments)

            The callback must:
            - Validate the current agent and authenticated user.
            - Check registry permissions.
            - Validate function arguments.
            - Execute authorized read-only tools.
            - Create approval proposals for business mutations.
            - Never execute unconfirmed mutations.

        system_instruction:
            Role-specific system instructions.

        temperature:
            Gemini response temperature.

        max_output_tokens:
            Maximum output token budget.

        max_tool_rounds:
            Maximum number of Gemini function-calling cycles.

    Returns:
        {
            "text": "Assistant response",
            "tool_calls": [
                {
                    "name": "search_products",
                    "arguments": {},
                    "result": {}
                }
            ]
        }

    IMPORTANT:
    This module does not decide whether a business mutation
    is authorized or approved. That responsibility belongs
    to the Django services, approvals and executor layers.
    """

    prompt, system_instruction = _validate_prompt(
        prompt,
        system_instruction,
        temperature,
        max_output_tokens,
    )

    if not callable(tool_executor):
        raise ValueError(
            "A valid Django tool executor is required."
        )

    if (
        isinstance(max_tool_rounds, bool)
        or not isinstance(max_tool_rounds, int)
    ):
        raise ValueError(
            "Maximum tool rounds must be an integer."
        )

    if not 1 <= max_tool_rounds <= MAX_TOOL_ROUNDS:
        raise ValueError(
            "Maximum tool rounds must be between 1 and 10."
        )

    configuration = _get_gemini_configuration()

    declarations = _build_function_declarations(
        function_declarations
    )

    if not declarations:
        raise ValueError(
            "At least one function declaration is required."
        )

    registered_names = {
        declaration.name
        for declaration in declarations
    }

    gemini_tool = types.Tool(
        function_declarations=declarations
    )

    generation_config = types.GenerateContentConfig(
        temperature=temperature,
        max_output_tokens=max_output_tokens,
        system_instruction=system_instruction,
        tools=[gemini_tool],
        tool_config=types.ToolConfig(
            function_calling_config=types.FunctionCallingConfig(
                mode="AUTO"
            )
        ),
    )

    # Gemini conversation for this generation request.
    contents = [prompt]

    tool_calls = []
    total_tool_calls = 0

    try:

        with _create_client(configuration) as client:

            for round_number in range(max_tool_rounds):

                response = client.models.generate_content(
                    model=configuration["model"],
                    contents=contents,
                    config=generation_config,
                )

                candidates = getattr(
                    response,
                    "candidates",
                    None,
                ) or []

                candidate = candidates[0] if candidates else None

                if candidate is None:
                    raise GeminiServiceError(
                        "Gemini returned an invalid response."
                    )

                model_content = getattr(
                    candidate,
                    "content",
                    None,
                )

                if model_content is None:
                    raise GeminiServiceError(
                        "Gemini returned an empty response."
                    )

                function_calls = _extract_function_calls(
                    model_content
                )

                # ---------------------------------------------
                # No function calls: return ordinary response.
                # ---------------------------------------------

                if not function_calls:

                    generated_text = _extract_response_text(
                        response
                    )

                    if not generated_text:
                        raise GeminiServiceError(
                            "Gemini returned an empty response."
                        )

                    return {
                        "text": generated_text,
                        "tool_calls": tool_calls,
                    }

                # Preserve the model's function-call message.
                contents.append(model_content)

                function_responses = []

                # ---------------------------------------------
                # Process requested functions through Django.
                # ---------------------------------------------

                for function_call in function_calls:

                    total_tool_calls += 1

                    if total_tool_calls > MAX_TOOL_CALLS_PER_REQUEST:
                        raise GeminiToolError(
                            "Gemini exceeded the maximum number "
                            "of permitted function calls."
                        )

                    function_name = getattr(
                        function_call,
                        "name",
                        None,
                    )

                    if not isinstance(function_name, str):
                        function_name = ""

                    arguments = {}

                    # -----------------------------------------
                    # Validate the requested function name.
                    # -----------------------------------------

                    if function_name not in registered_names:

                        result = {
                            "success": False,
                            "error": (
                                "This function is not available "
                                "for the current assistant."
                            ),
                        }

                    else:

                        try:

                            arguments = _normalize_function_arguments(
                                getattr(
                                    function_call,
                                    "args",
                                    None,
                                )
                            )

                        except ValueError:

                            result = {
                                "success": False,
                                "error": "Invalid function arguments.",
                            }

                        else:

                            try:

                                # Django decides whether this is:
                                # - An authorized read-only operation.
                                # - A mutation approval proposal.
                                #
                                # Gemini never executes business
                                # mutations directly.

                                result = tool_executor(
                                    function_name,
                                    arguments,
                                )

                                if not isinstance(result, dict):
                                    result = {
                                        "success": True,
                                        "data": result,
                                    }

                            except Exception as exc:

                                logger.exception(
                                    "GASLINK Django tool callback failed. "
                                    "Tool: %s. Error type: %s",
                                    function_name,
                                    type(exc).__name__,
                                )

                                result = {
                                    "success": False,
                                    "error": (
                                        "The requested operation "
                                        "could not be completed."
                                    ),
                                }

                    # Ensure the same safe arguments and results
                    # are available to the service layer.
                    safe_arguments = _json_safe(arguments)
                    safe_result = _json_safe(result)

                    tool_calls.append({
                        "name": function_name,
                        "arguments": safe_arguments,
                        "result": safe_result,
                        "round": round_number + 1,
                    })

                    # Return the actual Django result to Gemini.
                    function_responses.append(
                        types.Part.from_function_response(
                            name=function_name,
                            response=safe_result,
                        )
                    )

                # Send Django tool results back to Gemini.
                contents.append(
                    types.Content(
                        role="user",
                        parts=function_responses,
                    )
                )

            raise GeminiToolError(
                "Gemini exceeded the maximum number of "
                "function-calling rounds."
            )

    except (
        GeminiConfigurationError,
        GeminiServiceError,
        GeminiToolError,
    ):
        raise

    except Exception as exc:

        logger.exception(
            "GASLINK Gemini function calling failed. "
            "Error type: %s",
            type(exc).__name__,
        )

        raise GeminiServiceError(
            "The AI assistant could not complete this request. "
            "Please try again shortly."
        ) from exc
