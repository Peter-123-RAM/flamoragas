
"""
GASLINK Vendor AI Agent.

Handles vendor-facing AI conversations using the
central assistant service and vendor permissions.

Responsibilities:
- Vendor profile enquiries.
- Product listing assistance.
- Stock information enquiries.
- Incoming order enquiries.
- Business information assistance.
- Product and inventory management assistance.
- Approved vendor business operations.

Security:
- Requires an authenticated vendor account.
- Vendor ownership is enforced by Django.
- Vendor tools are controlled by the central action registry.
- Business modifications require the appropriate approval.
"""

from ai_assistant.permissions import (
    VENDOR,
    require_authenticated_user,
    require_role,
)

from ai_assistant.services import send_message


class VendorAgent:
    """
    AI agent for GASLINK vendors.
    """

    agent_type = VENDOR

    @staticmethod
    def _validate_user(user):
        """
        Ensure the user is authenticated and has the vendor role.
        """

        require_authenticated_user(user)
        require_role(user, VENDOR)

    @classmethod
    def respond(
        cls,
        user,
        message,
        conversation_id=None,
    ):
        """
        Generate a response to a vendor message.

        Args:
            user:
                Authenticated Django vendor.

            message:
                Vendor's message.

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
        Return tools permitted for the authenticated vendor.

        Tool selection is controlled centrally by the action
        registry to prevent unauthorized business operations.
        """

        cls._validate_user(user)

        from ai_assistant.actions.registry import (
            get_tools_for_agent,
        )

        return get_tools_for_agent(
            agent_type=VENDOR,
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
