
"""
GASLINK AI Assistant Admin

Provides administrative visibility into:
- AI conversations
- Conversation messages
- Proposed AI actions

Messages and action audit records are read-only in the admin
to help preserve the integrity of the conversation history.
"""

from django.contrib import admin

from .models import (
    AssistantAction,
    Conversation,
    Message,
)


@admin.register(Conversation)
class ConversationAdmin(admin.ModelAdmin):
    list_display = (
        "title",
        "user",
        "agent_type",
        "is_archived",
        "created_at",
        "last_message_at",
    )

    list_filter = (
        "agent_type",
        "is_archived",
        "created_at",
    )

    search_fields = (
        "title",
        "user__username",
        "user__email",
    )

    readonly_fields = (
        "id",
        "created_at",
        "updated_at",
        "last_message_at",
    )

    list_per_page = 25
    date_hierarchy = "created_at"

    ordering = ("-created_at",)

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Message)
class MessageAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "conversation",
        "sender_type",
        "created_at",
    )

    list_filter = (
        "sender_type",
        "created_at",
    )

    search_fields = (
        "content",
        "conversation__title",
        "conversation__user__username",
    )

    readonly_fields = (
        "id",
        "conversation",
        "sender_type",
        "content",
        "metadata",
        "input_tokens",
        "output_tokens",
        "created_at",
    )

    list_per_page = 30
    date_hierarchy = "created_at"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AssistantAction)
class AssistantActionAdmin(admin.ModelAdmin):
    list_display = (
        "action_name",
        "conversation",
        "status",
        "created_at",
        "confirmed_at",
        "executed_at",
    )

    list_filter = (
        "status",
        "created_at",
    )

    search_fields = (
        "action_name",
        "description",
        "conversation__title",
        "conversation__user__username",
    )

    readonly_fields = (
        "id",
        "conversation",
        "message",
        "action_name",
        "description",
        "payload",
        "status",
        "result",
        "expires_at",
        "confirmed_at",
        "executed_at",
        "created_at",
        "updated_at",
    )

    list_per_page = 25
    date_hierarchy = "created_at"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
