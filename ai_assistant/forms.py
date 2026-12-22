
"""
GASLINK AI Assistant Forms.

Provides secure input validation for:
- AI chat messages.
- Conversation selection.
- Conversation renaming.

Authentication, role permissions and conversation
ownership are enforced separately in the service layer.
"""

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError


# ==========================================================
# CONFIGURATION
# ==========================================================

MAX_MESSAGE_LENGTH = getattr(
    settings,
    "AI_ASSISTANT_MAX_MESSAGE_LENGTH",
    4000,
)

MAX_CONVERSATION_TITLE_LENGTH = 150


# ==========================================================
# CHAT FORM
# ==========================================================

class AssistantChatForm(forms.Form):
    """
    Validates messages submitted to the GASLINK AI Assistant.

    The conversation ID is optional:
    - Empty ID means start a new conversation.
    - Existing UUID means continue an existing conversation.

    The service layer must verify conversation ownership.
    """

    message = forms.CharField(
        label="Message",
        required=True,
        max_length=MAX_MESSAGE_LENGTH,
        strip=True,
        widget=forms.Textarea(
            attrs={
                "class": "ai-chat-input",
                "placeholder": "Ask GASLINK AI anything...",
                "rows": 2,
                "maxlength": MAX_MESSAGE_LENGTH,
                "autocomplete": "off",
                "required": True,
            }
        ),
        error_messages={
            "required": "Please enter a message.",
            "max_length": (
                f"Your message cannot exceed "
                f"{MAX_MESSAGE_LENGTH} characters."
            ),
        },
    )

    conversation_id = forms.UUIDField(
        required=False,
        widget=forms.HiddenInput(),
    )

    def clean_message(self):
        """
        Normalize and validate the submitted message.
        """

        message = self.cleaned_data.get("message", "")

        message = message.strip()

        if not message:
            raise ValidationError(
                "Please enter a message before sending."
            )

        if len(message) > MAX_MESSAGE_LENGTH:
            raise ValidationError(
                f"Your message cannot exceed "
                f"{MAX_MESSAGE_LENGTH} characters."
            )

        return message

    def clean_conversation_id(self):
        """
        Return the conversation UUID or None.

        Ownership verification happens in services.py.
        """

        return self.cleaned_data.get("conversation_id") or None


# ==========================================================
# CONVERSATION RENAME FORM
# ==========================================================

class ConversationRenameForm(forms.Form):
    """
    Validates a new title for an AI conversation.

    The view/service layer must verify that the
    conversation belongs to the authenticated user.
    """

    title = forms.CharField(
        label="Conversation title",
        required=True,
        max_length=MAX_CONVERSATION_TITLE_LENGTH,
        strip=True,
        widget=forms.TextInput(
            attrs={
                "class": "ai-conversation-title-input",
                "placeholder": "Enter conversation title",
                "maxlength": MAX_CONVERSATION_TITLE_LENGTH,
                "autocomplete": "off",
            }
        ),
        error_messages={
            "required": "Please enter a conversation title.",
            "max_length": (
                f"The conversation title cannot exceed "
                f"{MAX_CONVERSATION_TITLE_LENGTH} characters."
            ),
        },
    )

    def clean_title(self):
        """
        Normalize the conversation title.
        """

        title = self.cleaned_data.get("title", "").strip()

        if not title:
            raise ValidationError(
                "The conversation title cannot be empty."
            )

        return title
