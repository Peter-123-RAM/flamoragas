
"""
GASLINK Guest AI Agent.

Handles public AI conversations for visitors who have not
created an account or logged into GASLINK.

Responsibilities:
- Public LPG product discovery.
- Public vendor discovery.
- LPG product information.
- General GASLINK platform guidance.
- Registration and account assistance.
- General delivery and ordering guidance.

Security:
- Guests do not access private customer information.
- Guests do not access vendor management information.
- Guests do not access rider delivery records.
- Guests cannot perform authenticated business operations.
"""

from ai_assistant.permissions import (
    GUEST,
    require_guest_or_authenticated_user,
)

from ai_assistant.services import send_message


class GuestAgent:
    """
    Public AI agent for unauthenticated GASLINK visitors.
    """

    agent_type = GUEST

    @staticmethod
    def _validate_user(user):
        """
        Ensure the visitor is either:
        - Anonymous, or
        - An explicitly supported guest context.

        Authenticated users should use their own role agent.
        """

        require_guest_or_authenticated_user(user)

        if user is not None and getattr(
            user,
            "is_authenticated",
            False,
        ):
            raise PermissionError(
                "Authenticated users cannot use the guest agent. "
                "Please use your account's assistant."
            )

    @classmethod
    def respond(
        cls,
        user,
        message,
        conversation_id=None,
        guest_session_hash=None,
    ):
        """
        Generate a public guest response.

        Args:
            user:
                Django AnonymousUser or None.

            message:
                Visitor's message.

            conversation_id:
                Optional guest conversation UUID.

            guest_session_hash:
                Hash identifying the current guest session.
                This is used to protect conversation ownership.

        Returns:
            Result from the central assistant service.
        """

        cls._validate_user(user)

        if not guest_session_hash:
            raise ValueError(
                "A valid guest session is required."
            )

        return send_message(
            user=user,
            message=message,
            conversation_id=conversation_id,
            guest_session_hash=guest_session_hash,
        )

    @classmethod
    def get_available_tools(cls, user):
        """
        Return public tools available to guests.

        Guest tools must be implemented separately in the
        action registry. Authenticated customer tools must
        never be exposed to guests.
        """

        cls._validate_user(user)

        from ai_assistant.actions.registry import (
            get_tools_for_agent,
        )

        return get_tools_for_agent(
            agent_type=GUEST,
            user=user,
        )

    @classmethod
    def handle_message(
        cls,
        user,
        message,
        conversation_id=None,
        guest_session_hash=None,
    ):
        """Alias for respond(), for agent orchestration."""

        return cls.respond(
            user=user,
            message=message,
            conversation_id=conversation_id,
            guest_session_hash=guest_session_hash,
        )
