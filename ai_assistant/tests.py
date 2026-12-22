
"""
GASLINK / FLAMORA AI Assistant
Automated Action Approval and Execution Tests

Tests:
- Action proposal creation.
- Action ownership.
- Confirmation.
- Rejection.
- Expiration.
- Execution authorization.
- Successful execution recording.
- Failed execution recording.
- Guest restrictions.
- Unsupported role restrictions.
- Payload validation.

These tests do not execute real GASLINK orders, payments,
stock changes, products or deliveries.
"""

from datetime import timedelta
from unittest.mock import patch

from django.core.exceptions import (
    PermissionDenied,
    ValidationError,
)
from django.test import TestCase
from django.utils import timezone

from accounts.models import User

from ai_assistant.models import (
    AssistantAction,
    Conversation,
    Message,
)

from ai_assistant.actions.approvals import (
    propose_action,
    get_action_for_user,
    confirm_action,
    reject_action,
    expire_action,
    get_confirmed_action_for_execution,
    mark_action_executed,
    mark_action_failed,
)

from ai_assistant.actions.executor import (
    execute_action,
    get_execution_status,
)

from ai_assistant.actions.validators import (
    validate_action_payload,
)


class ActionApprovalTestCase(TestCase):
    """
    Shared test setup for authenticated AI action workflows.
    """

    def setUp(self):
        self.customer = User.objects.create_user(
            username="test_customer",
            email="customer@example.com",
            password="TestPassword123!",
            role=User.Role.CUSTOMER,
            is_active=True,
        )

        self.other_customer = User.objects.create_user(
            username="other_customer",
            email="other@example.com",
            password="TestPassword123!",
            role=User.Role.CUSTOMER,
            is_active=True,
        )

        self.vendor = User.objects.create_user(
            username="test_vendor",
            email="vendor@example.com",
            password="TestPassword123!",
            role=User.Role.VENDOR,
            is_active=True,
        )

        self.rider = User.objects.create_user(
            username="test_rider",
            email="rider@example.com",
            password="TestPassword123!",
            role=User.Role.RIDER,
            is_active=True,
        )

        self.admin = User.objects.create_user(
            username="test_admin",
            email="admin@example.com",
            password="TestPassword123!",
            role=User.Role.ADMIN,
            is_active=True,
            is_staff=True,
        )

        self.conversation = Conversation.objects.create(
            user=self.customer,
            agent_type=Conversation.AgentType.CUSTOMER,
            title="Customer action test",
        )

        self.other_conversation = Conversation.objects.create(
            user=self.other_customer,
            agent_type=Conversation.AgentType.CUSTOMER,
            title="Other customer conversation",
        )

        self.message = Message.objects.create(
            conversation=self.conversation,
            sender_type=Message.SenderType.ASSISTANT,
            content="I can prepare this operation for your approval.",
        )

        self.valid_action_name = "test_customer_operation"

        self.valid_description = (
            "Test operation requiring explicit user confirmation."
        )

        self.valid_payload = {
            "reference": "TEST-001",
        }

    def create_proposal(
        self,
        user=None,
        conversation=None,
        action_name=None,
        description=None,
        payload=None,
        expires_in_minutes=10,
        message=None,
    ):
        """
        Create a proposal using the actual approval service.
        """
        return propose_action(
            user=user or self.customer,
            conversation=conversation or self.conversation,
            action_name=action_name or self.valid_action_name,
            description=description or self.valid_description,
            payload=(
                self.valid_payload
                if payload is None
                else payload
            ),
            message=message,
            expires_in_minutes=expires_in_minutes,
        )


class ActionProposalTests(ActionApprovalTestCase):
    """Test creation and retrieval of action proposals."""

    def test_valid_proposal_is_created(self):
        action = self.create_proposal()

        self.assertIsInstance(action, AssistantAction)

        self.assertEqual(
            action.status,
            AssistantAction.Status.PROPOSED,
        )

        self.assertEqual(
            action.conversation,
            self.conversation,
        )

        self.assertEqual(
            action.action_name,
            self.valid_action_name,
        )

        self.assertEqual(
            action.payload,
            self.valid_payload,
        )

        self.assertIsNotNone(action.expires_at)

    def test_proposal_can_reference_its_message(self):
        action = self.create_proposal(
            message=self.message,
        )

        self.assertEqual(
            action.message,
            self.message,
        )

    def test_message_from_another_conversation_is_rejected(self):
        other_message = Message.objects.create(
            conversation=self.other_conversation,
            sender_type=Message.SenderType.ASSISTANT,
            content="Another conversation message.",
        )

        with self.assertRaises(ValidationError):
            self.create_proposal(
                message=other_message,
            )

    def test_user_cannot_propose_in_another_users_conversation(self):
        with self.assertRaises(
            (PermissionDenied, ValidationError)
        ):
            self.create_proposal(
                user=self.customer,
                conversation=self.other_conversation,
            )

    def test_invalid_expiry_duration_is_rejected(self):
        for minutes in (0, -1, 61, True, "10"):
            with self.subTest(minutes=minutes):
                with self.assertRaises(ValidationError):
                    self.create_proposal(
                        expires_in_minutes=minutes,
                    )

    def test_unsupported_action_name_is_rejected(self):
        with self.assertRaises(ValidationError):
            self.create_proposal(
                action_name="Invalid Action Name",
            )

    def test_action_payload_with_identity_override_is_rejected(self):
        with self.assertRaises(ValidationError):
            self.create_proposal(
                payload={
                    "reference": "TEST-001",
                    "user_id": self.other_customer.pk,
                },
            )

    def test_user_can_retrieve_own_action(self):
        action = self.create_proposal()

        retrieved = get_action_for_user(
            self.customer,
            action.pk,
        )

        self.assertEqual(
            retrieved.pk,
            action.pk,
        )

    def test_another_user_cannot_retrieve_action(self):
        action = self.create_proposal()

        with self.assertRaises(
            (PermissionDenied, ValidationError)
        ):
            get_action_for_user(
                self.other_customer,
                action.pk,
            )


class ActionConfirmationTests(ActionApprovalTestCase):
    """Test explicit confirmation and rejection."""

    def test_customer_can_confirm_own_proposal(self):
        action = self.create_proposal()

        confirmed = confirm_action(
            self.customer,
            action.pk,
        )

        self.assertEqual(
            confirmed.status,
            AssistantAction.Status.CONFIRMED,
        )

        self.assertIsNotNone(
            confirmed.confirmed_at,
        )

    def test_confirmation_does_not_execute_action(self):
        action = self.create_proposal()

        confirmed = confirm_action(
            self.customer,
            action.pk,
        )

        self.assertEqual(
            confirmed.status,
            AssistantAction.Status.CONFIRMED,
        )

        self.assertIsNone(
            confirmed.executed_at,
        )

    def test_another_user_cannot_confirm_proposal(self):
        action = self.create_proposal()

        with self.assertRaises(
            (PermissionDenied, ValidationError)
        ):
            confirm_action(
                self.other_customer,
                action.pk,
            )

    def test_rejected_action_is_marked_rejected(self):
        action = self.create_proposal()

        rejected = reject_action(
            self.customer,
            action.pk,
        )

        self.assertEqual(
            rejected.status,
            AssistantAction.Status.REJECTED,
        )

    def test_rejected_action_cannot_be_confirmed(self):
        action = self.create_proposal()

        reject_action(
            self.customer,
            action.pk,
        )

        with self.assertRaises(ValidationError):
            confirm_action(
                self.customer,
                action.pk,
            )

    def test_confirmed_action_cannot_be_rejected(self):
        action = self.create_proposal()

        confirm_action(
            self.customer,
            action.pk,
        )

        with self.assertRaises(ValidationError):
            reject_action(
                self.customer,
                action.pk,
            )

    def test_action_cannot_be_confirmed_twice(self):
        action = self.create_proposal()

        confirm_action(
            self.customer,
            action.pk,
        )

        with self.assertRaises(ValidationError):
            confirm_action(
                self.customer,
                action.pk,
            )


class ActionExpirationTests(ActionApprovalTestCase):
    """Test action expiry."""

    def test_overdue_proposal_is_expired(self):
        action = self.create_proposal()

        action.expires_at = timezone.now() - timedelta(minutes=5)

        action.save(
            update_fields=["expires_at"],
        )

        expired = expire_action(action)

        self.assertEqual(
            expired.status,
            AssistantAction.Status.EXPIRED,
        )

    def test_final_status_is_not_overwritten(self):
        action = self.create_proposal()

        action.status = AssistantAction.Status.REJECTED

        action.save(
            update_fields=["status"],
        )

        result = expire_action(action)

        self.assertEqual(
            result.status,
            AssistantAction.Status.REJECTED,
        )

    def test_expired_action_cannot_be_confirmed(self):
        action = self.create_proposal()

        action.expires_at = timezone.now() - timedelta(minutes=5)

        action.save(
            update_fields=["expires_at"],
        )

        with self.assertRaises(ValidationError):
            confirm_action(
                self.customer,
                action.pk,
            )


class ActionExecutionApprovalTests(ActionApprovalTestCase):
    """
    Test approval functions used by the execution engine.

    No real business handler is called in this test class.
    """

    def test_unconfirmed_action_cannot_be_retrieved_for_execution(self):
        action = self.create_proposal()

        with self.assertRaises(ValidationError):
            get_confirmed_action_for_execution(
                self.customer,
                action.pk,
            )

    def test_confirmed_action_can_be_retrieved_for_execution(self):
        action = self.create_proposal()

        confirm_action(
            self.customer,
            action.pk,
        )

        confirmed = get_confirmed_action_for_execution(
            self.customer,
            action.pk,
        )

        self.assertEqual(
            confirmed.status,
            AssistantAction.Status.CONFIRMED,
        )

    def test_successful_execution_can_be_recorded(self):
        action = self.create_proposal()

        confirm_action(
            self.customer,
            action.pk,
        )

        result = {
            "success": True,
            "reference": "TEST-RESULT-001",
        }

        executed = mark_action_executed(
            self.customer,
            action.pk,
            result=result,
        )

        self.assertEqual(
            executed.status,
            AssistantAction.Status.EXECUTED,
        )

        self.assertEqual(
            executed.result,
            result,
        )

        self.assertIsNotNone(
            executed.executed_at,
        )

    def test_failed_execution_can_be_recorded(self):
        action = self.create_proposal()

        confirm_action(
            self.customer,
            action.pk,
        )

        failed = mark_action_failed(
            self.customer,
            action.pk,
            "Simulated test failure.",
        )

        self.assertEqual(
            failed.status,
            AssistantAction.Status.FAILED,
        )

        self.assertFalse(
            failed.result["success"],
        )

    def test_executed_action_cannot_be_executed_again(self):
        action = self.create_proposal()

        confirm_action(
            self.customer,
            action.pk,
        )

        mark_action_executed(
            self.customer,
            action.pk,
            result={"success": True},
        )

        with self.assertRaises(ValidationError):
            mark_action_executed(
                self.customer,
                action.pk,
                result={"success": True},
            )

    def test_failed_action_cannot_be_marked_executed(self):
        action = self.create_proposal()

        confirm_action(
            self.customer,
            action.pk,
        )

        mark_action_failed(
            self.customer,
            action.pk,
            "Simulated failure.",
        )

        with self.assertRaises(ValidationError):
            mark_action_executed(
                self.customer,
                action.pk,
                result={"success": True},
            )

    def test_action_status_can_be_retrieved(self):
        action = self.create_proposal()

        status = get_execution_status(
            self.customer,
            action.pk,
        )

        self.assertEqual(
            status["action_id"],
            str(action.pk),
        )

        self.assertEqual(
            status["status"],
            AssistantAction.Status.PROPOSED,
        )


class ActionRoleSecurityTests(ActionApprovalTestCase):
    """Test guest, inactive and unsupported-role restrictions."""

    def test_admin_cannot_create_business_action(self):
        admin_conversation = Conversation.objects.create(
            user=self.admin,
            agent_type=Conversation.AgentType.CUSTOMER,
            title="Unsupported admin conversation",
        )

        with self.assertRaises(
            (PermissionDenied, ValidationError)
        ):
            propose_action(
                user=self.admin,
                conversation=admin_conversation,
                action_name=self.valid_action_name,
                description=self.valid_description,
                payload=self.valid_payload,
            )

    def test_inactive_user_cannot_create_action(self):
        inactive_user = User.objects.create_user(
            username="inactive_customer",
            email="inactive@example.com",
            password="TestPassword123!",
            role=User.Role.CUSTOMER,
            is_active=False,
        )

        conversation = Conversation.objects.create(
            user=inactive_user,
            agent_type=Conversation.AgentType.CUSTOMER,
            title="Inactive user conversation",
        )

        with self.assertRaises(
            (PermissionDenied, ValidationError)
        ):
            propose_action(
                user=inactive_user,
                conversation=conversation,
                action_name=self.valid_action_name,
                description=self.valid_description,
                payload=self.valid_payload,
            )

    def test_vendor_cannot_use_customer_conversation(self):
        with self.assertRaises(
            (PermissionDenied, ValidationError)
        ):
            propose_action(
                user=self.vendor,
                conversation=self.conversation,
                action_name=self.valid_action_name,
                description=self.valid_description,
                payload=self.valid_payload,
            )

    def test_rider_cannot_use_customer_conversation(self):
        with self.assertRaises(
            (PermissionDenied, ValidationError)
        ):
            propose_action(
                user=self.rider,
                conversation=self.conversation,
                action_name=self.valid_action_name,
                description=self.valid_description,
                payload=self.valid_payload,
            )

    def test_guest_conversation_cannot_be_used_for_business_action(self):
        guest_conversation = Conversation.objects.create(
            user=None,
            guest_session_hash="a" * 64,
            agent_type=Conversation.AgentType.GUEST,
            title="Guest conversation",
        )

        with self.assertRaises(
            (PermissionDenied, ValidationError)
        ):
            propose_action(
                user=None,
                conversation=guest_conversation,
                action_name=self.valid_action_name,
                description=self.valid_description,
                payload=self.valid_payload,
            )


class ActionPayloadValidationTests(ActionApprovalTestCase):
    """Test the shared action payload validator."""

    def test_valid_json_payload_is_accepted(self):
        payload = {
            "reference": "TEST-001",
            "quantity": 2,
            "enabled": True,
        }

        validated = validate_action_payload(payload)

        self.assertEqual(
            validated,
            payload,
        )

    def test_non_dictionary_payload_is_rejected(self):
        with self.assertRaises(ValidationError):
            validate_action_payload(
                ["invalid"],
            )

    def test_user_identity_field_is_rejected(self):
        with self.assertRaises(ValidationError):
            validate_action_payload(
                {
                    "user_id": self.customer.pk,
                },
            )

    def test_non_json_payload_is_rejected(self):
        with self.assertRaises(ValidationError):
            validate_action_payload(
                {
                    "invalid": object(),
                },
            )
