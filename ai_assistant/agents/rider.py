
"""
GASLINK Rider AI Agent.

Handles rider-facing AI conversations using the
central assistant service and rider permissions.

Responsibilities:
- Assigned delivery enquiries.
- Delivery information.
- Customer destination information.
- Delivery status enquiries.
- Rider operational assistance.
- Authorized delivery management.

Security:
- Requires an authenticated rider account.
- Rider delivery ownership is enforced by Django.
- Only permitted rider tools are exposed.
- Delivery modifications require the appropriate approval.
- Existing delivery business rules must be preserved.
"""

from ai_assistant.permissions import (
    RIDER,
    require_authenticated_user,
    require_role,
)

from ai_assistant.services import send_message


class RiderAgent:
    """
    AI agent for GASLINK delivery riders.
    """

    agent_type = RIDER

    @staticmethod
    def _validate_user(user):
        """
        Ensure the user is authenticated and has the rider role.
        """

        require_authenticated_user(user)
        require_role(user, RIDER)

    @classmethod
    def respond(
        cls,
        user,
        message,
        conversation_id=None,
    ):
        """
        Generate a response to a rider message.

        Args:
            user:
                Authenticated Django rider.

            message:
                Rider's message.

            conversation_id:
                Optional existing conversation UUID.

        Returns:
            Result returned by the central assistant service.
        """

        cls._validate_user(user)

        return send_message(
            user=user,
            message=message,
            conversation_id=conversation_id,
        )

    @classmethod
    def get_available_tools(cls, user):
        """
        Return tools permitted for the authenticated rider.

        The action registry controls which delivery operations
        and enquiries are available to this rider.
        """

        cls._validate_user(user)

        from ai_assistant.actions.registry import (
            get_tools_for_agent,
        )

        return get_tools_for_agent(
            agent_type=RIDER,
            user=user,
        )

    @classmethod
    def handle_message(
        cls,
        user,
        message,
        conversation_id=None,
    ):
        """
        Alias for respond(), for agent orchestration.
        """

        return cls.respond(
            user=user,
            message=message,
            conversation_id=conversation_id,
        )
