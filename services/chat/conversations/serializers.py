"""Request and response bodies (docs/openapi/chat.yaml)."""

from rest_framework import serializers

from conversations.models import Conversation, Message


class CreateConversationRequestSerializer(serializers.Serializer):
    language = serializers.CharField(max_length=10, required=False)
    external_ref = serializers.CharField(max_length=200, required=False)


class ConversationSerializer(serializers.ModelSerializer):
    ticket_id = serializers.SerializerMethodField()
    message_count = serializers.SerializerMethodField()
    unanswered_count = serializers.SerializerMethodField()
    first_question = serializers.SerializerMethodField()

    class Meta:
        model = Conversation
        fields = [
            "id",
            "status",
            "channel",
            "language",
            "external_ref",
            "ticket_id",
            "created_at",
            "last_message_at",
            "message_count",
            "unanswered_count",
            "first_question",
        ]

    def get_ticket_id(self, conversation) -> str | None:
        # The open ticket while handed_off (decision 0035)
        return str(conversation.ticket_id) if conversation.ticket_id else None

    def get_message_count(self, conversation) -> int:
        # Counted by the query (views._with_counts); a conversation just started has none
        return getattr(conversation, "message_count", 0)

    def get_unanswered_count(self, conversation) -> int:
        # Assistant answers that said "I don't know" (decision 0037), counted by the query
        return getattr(conversation, "unanswered_count", 0)

    def get_first_question(self, conversation) -> str | None:
        # The visitor's first message (masked), for the dashboard list (decision 0037)
        return getattr(conversation, "first_question", None)


class ConversationFilterSerializer(serializers.Serializer):
    """Query parameters of the history list (GET /v1/chat/conversations)."""

    status = serializers.ChoiceField(choices=Conversation.Status.choices, required=False)
    channel = serializers.ChoiceField(choices=Conversation.Channel.choices, required=False)
    # Only conversations with an answer the assistant could not give (decision 0037)
    unanswered = serializers.BooleanField(required=False)
    # Words in a question or answer, searched in the stored (masked) text (decision 0038)
    search = serializers.CharField(max_length=200, required=False, allow_blank=True)
    to = serializers.DateTimeField(required=False)
    # "page" and "page_size" are read by the pagination

    def get_fields(self):
        fields = super().get_fields()
        fields["from"] = serializers.DateTimeField(required=False)  # "from" is a Python word
        return fields


class CreateConversationResponseSerializer(serializers.Serializer):
    conversation = ConversationSerializer()
    conversation_token = serializers.CharField()
    expires_at = serializers.DateTimeField()


class SourceSerializer(serializers.Serializer):
    title = serializers.CharField()
    url = serializers.CharField(allow_null=True)
    page = serializers.IntegerField(allow_null=True)
    knowledge_source_id = serializers.UUIDField()


class MessageImageSerializer(serializers.Serializer):
    """A picture shown with an answer (decision 0041); its link: .../images/{id}."""

    knowledge_source_id = serializers.UUIDField()
    name = serializers.CharField()


class ImageUrlSerializer(serializers.Serializer):
    url = serializers.URLField()
    name = serializers.CharField()
    content_type = serializers.CharField()
    expires_at = serializers.DateTimeField()


class MessageSerializer(serializers.ModelSerializer):
    conversation_id = serializers.UUIDField()
    sources = SourceSerializer(many=True)
    images = MessageImageSerializer(many=True)
    agent = serializers.SerializerMethodField()
    input_type = serializers.SerializerMethodField()
    audio_id = serializers.SerializerMethodField()
    unanswered = serializers.SerializerMethodField()

    class Meta:
        model = Message
        fields = [
            "id",
            "conversation_id",
            "role",
            "content",
            "sources",
            "images",
            "agent",
            "created_at",
            "input_type",
            "audio_id",
            "unanswered",
        ]

    def get_agent(self, message) -> dict | None:
        """Agent messages: the specialist (decision 0035). Messages are dicts (views._out)."""
        if message.get("role") != Message.Role.AGENT or not message.get("agent_id"):
            return None
        return {"id": str(message["agent_id"]), "name": message.get("agent_name") or ""}

    def get_unanswered(self, message) -> bool:
        """The assistant could not answer this one (decision 0037)."""
        return bool(message.get("unanswered"))

    def get_input_type(self, message) -> str:
        return "text"

    def get_audio_id(self, message) -> str | None:
        return None


class MessageFilterSerializer(serializers.Serializer):
    """GET .../messages?after=<time> (decision 0035): only newer messages, for polling."""

    after = serializers.DateTimeField(required=False)


class UserRefSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    name = serializers.CharField(max_length=200)


class AgentMessageRequestSerializer(serializers.Serializer):
    message = serializers.CharField(min_length=1, max_length=4000)
    ticket_id = serializers.UUIDField()
    agent = UserRefSerializer()


class AgentMessageResponseSerializer(serializers.Serializer):
    message_id = serializers.UUIDField()


class HandoffEventRequestSerializer(serializers.Serializer):
    event_id = serializers.UUIDField()
    event = serializers.ChoiceField(choices=["assigned", "waiting", "resolved", "reopened"])
    ticket_id = serializers.UUIDField()
    agent = UserRefSerializer(required=False, allow_null=True, default=None)
    query_type_name = serializers.CharField(
        max_length=50, required=False, allow_null=True, allow_blank=True, default=None
    )


class HandoffRequestSerializer(serializers.Serializer):
    note = serializers.CharField(
        max_length=1000, required=False, allow_blank=True, trim_whitespace=True
    )


class HandoffResponseSerializer(serializers.Serializer):
    conversation = ConversationSerializer()
    ticket_id = serializers.UUIDField()


class SendMessageRequestSerializer(serializers.Serializer):
    conversation_id = serializers.UUIDField()
    content = serializers.CharField(max_length=4000, trim_whitespace=True)


class ChatReplySerializer(serializers.Serializer):
    user_message = MessageSerializer()
    answer = MessageSerializer()
    escalated = serializers.BooleanField()
