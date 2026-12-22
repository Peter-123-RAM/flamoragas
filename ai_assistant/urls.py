
"""
GASLINK AI Assistant URL Configuration.
"""

from django.urls import path

from . import views


app_name = "ai_assistant"


urlpatterns = [

    # Main AI chat page
    path(
        "",
        views.chat,
        name="chat",
    ),

    # Send a message
    path(
        "send/",
        views.send_chat_message,
        name="send_message",
    ),

    # Retrieve conversation history
    path(
        "history/",
        views.conversation_history,
        name="history",
    ),

    # Open a conversation
    path(
        "conversation/<uuid:conversation_id>/",
        views.conversation_detail,
        name="conversation_detail",
    ),

    # Rename a conversation
    path(
        "conversation/<uuid:conversation_id>/rename/",
        views.rename_chat_conversation,
        name="rename_conversation",
    ),

    # Archive a conversation
    path(
        "conversation/<uuid:conversation_id>/archive/",
        views.archive_chat_conversation,
        name="archive_conversation",
    ),

]
