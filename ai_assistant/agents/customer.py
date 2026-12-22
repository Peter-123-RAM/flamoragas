
"""
GASLINK Customer AI Agent.

Handles customer-facing AI conversations using the
central assistant service and customer permissions.

Responsibilities:
- Product discovery assistance.
- Vendor search assistance.
- Product information.
- Customer order enquiries.
- Order and delivery information.
- Shopping and checkout assistance.
- Authorized customer operations.

Security:
- Requires an authenticated customer account.
- Customers can only access their own orders.
- Customer tools are controlled by the central action registry.
- Order placement and other sensitive operations require
  the appropriate approval.
- Existing payment and order business rules must be preserved.
"""

from ai_assistant.permissions import (
    CUSTOMER,
    require_authenticated_user,
    require_role,
)

from ai_assistant.services import send_message


class CustomerAgent:
    """
    AI agent for GASLINK customers.
    """

    agent_type = CUSTOMER

    @staticmethod
    def _validate_user(user):
        """
        Ensure the user is authenticated and has the customer role.
        """

        require_authenticated_user(user)
        require_role(user, CUSTOMER)

    @classmethod
    def respond(
        cls,
        user,
        message,
        conversation_id=None,
    ):
        """
        Generate a response to a customer message.

        Args:
            user:
                Authenticated Django customer.

            message:
                Customer's message.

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
        Return tools permitted for the authenticated customer.

        The central action registry controls the available
        tools and prevents access to other users' information.
        """

        cls._validate_user(user)

        from ai_assistant.actions.registry import (
            get_tools_for_agent,
        )

        return get_tools_for_agent(
            agent_type=CUSTOMER,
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
