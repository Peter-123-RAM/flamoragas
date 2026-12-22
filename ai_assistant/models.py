
"""
GASLINK AI Assistant Models

Stores AI conversations, messages and proposed business actions.

Security principles:
- Authenticated conversations belong to their authenticated user.
- Guest conversations belong to a server-managed guest session.
- Guest conversations cannot access authenticated users' records.
- Messages are accessible through their conversation.
- AI actions remain proposals until explicitly confirmed.
- Confirmed actions must be claimed before execution.
- Execution claims use unique tokens and leases.
- Idempotency keys identify individual action attempts.
- The AI assistant does not independently process payments,
  deduct stock, complete deliveries or modify orders.
- Actual business operations must use existing Django services.
"""

import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone


class Conversation(models.Model):
    """A conversation between a GASLINK user or guest and the AI."""

    class AgentType(models.TextChoices):
        GUEST = "GUEST", "Public Assistant"
        CUSTOMER = "CUSTOMER", "Customer Assistant"
        VENDOR = "VENDOR", "Vendor Assistant"
        RIDER = "RIDER", "Rider Assistant"

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="ai_conversations",
        null=True,
        blank=True,
    )

    guest_session_hash = models.CharField(
        max_length=64,
        null=True,
        blank=True,
        help_text=(
            "SHA-256 hash of the Django session key "
            "for guest conversations."
        ),
    )

    agent_type = models.CharField(
        max_length=20,
        choices=AgentType.choices,
    )

    title = models.CharField(
        max_length=200,
        default="New conversation",
    )

    is_archived = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    last_message_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    class Meta:
        ordering = ["-last_message_at", "-created_at"]

        indexes = [
            models.Index(
                fields=["user", "agent_type"],
                name="ai_conv_user_agent_idx",
            ),
            models.Index(
                fields=["user", "is_archived"],
                name="ai_conv_user_arch_idx",
            ),
            models.Index(
                fields=["guest_session_hash", "agent_type"],
                name="ai_conv_guest_agent_idx",
            ),
            models.Index(
                fields=["-last_message_at"],
                name="ai_conv_last_msg_idx",
            ),
        ]

        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(
                        user__isnull=False,
                        guest_session_hash__isnull=True,
                    )
                    | Q(
                        user__isnull=True,
                        guest_session_hash__isnull=False,
                    )
                ),
                name="ai_conv_owner_check",
            ),
        ]

    def __str__(self):
        return (
            f"{self.title} ({self.get_agent_type_display()})"
        )

    def touch(self):
        """Update the last-message timestamp."""

        self.last_message_at = timezone.now()

        self.save(
            update_fields=[
                "last_message_at",
                "updated_at",
            ]
        )


class Message(models.Model):
    """Stores individual messages inside an AI conversation."""

    class SenderType(models.TextChoices):
        USER = "USER", "User"
        ASSISTANT = "ASSISTANT", "AI Assistant"
        TOOL = "TOOL", "System Tool"
        SYSTEM = "SYSTEM", "System Instruction"

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    conversation = models.ForeignKey(
        Conversation,
        on_delete=models.CASCADE,
        related_name="messages",
    )

    sender_type = models.CharField(
        max_length=20,
        choices=SenderType.choices,
    )

    content = models.TextField()

    metadata = models.JSONField(
        default=dict,
        blank=True,
        help_text="Additional message information stored as JSON.",
    )

    input_tokens = models.PositiveIntegerField(
        null=True,
        blank=True,
    )

    output_tokens = models.PositiveIntegerField(
        null=True,
        blank=True,
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]

        indexes = [
            models.Index(
                fields=["conversation", "created_at"],
                name="ai_msg_conv_created_idx",
            ),
            models.Index(
                fields=["sender_type", "created_at"],
                name="ai_msg_sender_created_idx",
            ),
        ]

    def __str__(self):
        return (
            f"{self.get_sender_type_display()} - "
            f"{self.conversation.title}"
        )

    def save(self, *args, **kwargs):
        is_new = self._state.adding

        super().save(*args, **kwargs)

        if is_new:
            Conversation.objects.filter(
                pk=self.conversation_id
            ).update(
                last_message_at=self.created_at,
                updated_at=timezone.now(),
            )


class AssistantAction(models.Model):
    """
    Records an action proposed by the AI assistant.

    Lifecycle:

        PROPOSED
            |
            | User confirms
            v
        CONFIRMED
            |
            | Executor claims action
            v
        EXECUTING
            |
            +------> EXECUTED
            |
            +------> FAILED

        PROPOSED / CONFIRMED
            |
            +------> REJECTED
            |
            +------> EXPIRED

    An action is never executed merely because Gemini proposes it.

    Execution must:
    - Belong to the authenticated user.
    - Be explicitly confirmed.
    - Be authorized against the current user's role.
    - Be claimed by the server-side executor.
    - Use its execution token to protect against stale workers.
    - Use its idempotency key when coordinating with business services.

    Guest users cannot execute authenticated business operations.

    Business services must enforce idempotency independently
    wherever external side effects are involved.
    """

    class Status(models.TextChoices):
        PROPOSED = "PROPOSED", "Awaiting Confirmation"
        CONFIRMED = "CONFIRMED", "Confirmed by User"
        EXECUTING = "EXECUTING", "Execution in Progress"
        REJECTED = "REJECTED", "Rejected by User"
        EXECUTED = "EXECUTED", "Successfully Executed"
        FAILED = "FAILED", "Execution Failed"
        EXPIRED = "EXPIRED", "Expired"

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    conversation = models.ForeignKey(
        Conversation,
        on_delete=models.CASCADE,
        related_name="actions",
    )

    message = models.ForeignKey(
        Message,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="proposed_actions",
    )

    action_name = models.CharField(
        max_length=100,
        help_text="Internal name of the proposed operation.",
    )

    description = models.TextField(
        help_text="Human-readable explanation of the proposed action.",
    )

    payload = models.JSONField(
        default=dict,
        blank=True,
        help_text="Structured arguments for the proposed operation.",
    )

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PROPOSED,
        db_index=True,
    )

    result = models.JSONField(
        default=dict,
        blank=True,
        help_text="Structured result after an attempted execution.",
    )

    # Mandatory unique identifier for coordinating execution retries.
    # Generated in save() rather than by a field default.
    idempotency_key = models.UUIDField(
        unique=True,
        editable=False,
        help_text=(
            "Unique key identifying this action across execution retries."
        ),
    )

    # Execution claim information.
    execution_token = models.UUIDField(
        null=True,
        blank=True,
        editable=False,
        help_text=(
            "Unique token identifying the worker currently "
            "authorized to execute this action."
        ),
    )

    execution_started_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Time at which execution was claimed.",
    )

    execution_lease_expires_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=(
            "Time after which an abandoned execution claim "
            "may be considered for recovery."
        ),
    )

    execution_attempts = models.PositiveSmallIntegerField(
        default=0,
        help_text="Number of times execution has been claimed.",
    )

    expires_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    confirmed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    executed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

        indexes = [
            models.Index(
                fields=["conversation", "status"],
                name="ai_action_conv_status_idx",
            ),
            models.Index(
                fields=["status", "created_at"],
                name="ai_action_status_created_idx",
            ),
            models.Index(
                fields=["status", "execution_lease_expires_at"],
                name="ai_action_lease_idx",
            ),
        ]

        constraints = [
            models.CheckConstraint(
                condition=Q(execution_attempts__gte=0),
                name="ai_action_attempts_nonnegative",
            ),
        ]

    def save(self, *args, **kwargs):
        """
        Generate an idempotency key automatically.

        Every new action receives its own UUID before it is saved.
        Existing action keys are preserved during subsequent updates.
        """

        if not self.idempotency_key:
            self.idempotency_key = uuid.uuid4()

        super().save(*args, **kwargs)

    def __str__(self):
        return (
            f"{self.action_name} - "
            f"{self.get_status_display()}"
        )

    @property
    def is_pending_confirmation(self):
        """Whether the action is still awaiting user confirmation."""

        return (
            self.status == self.Status.PROPOSED
            and (
                self.expires_at is None
                or self.expires_at > timezone.now()
            )
        )

    @property
    def is_executing(self):
        """Whether the action currently has an execution claim."""

        return self.status == self.Status.EXECUTING

    @property
    def has_active_execution_lease(self):
        """Whether an executing action has a lease that has not expired."""

        return (
            self.status == self.Status.EXECUTING
            and self.execution_token is not None
            and self.execution_lease_expires_at is not None
            and self.execution_lease_expires_at > timezone.now()
        )

    @property
    def is_final(self):
        """Whether the action has reached a terminal status."""

        return self.status in {
            self.Status.REJECTED,
            self.Status.EXECUTED,
            self.Status.FAILED,
            self.Status.EXPIRED,
        }
