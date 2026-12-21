"""Request and response bodies (docs/openapi/chat.yaml)."""

from rest_framework import serializers

from conversations.models import Conversation, Message


class CreateConversationRequestSerializer(serializers.Serializer):
    language = serializers.CharField(max_length=10, required=False)
    external_ref = serializers.CharField(max_length=200, required=False)


class ConversationSerializer(serializers.ModelSerializer):
    ticket_id = serializers.SerializerMethodField()
    message_count = serializers.SerializerMethodField()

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
        ]

    def get_ticket_id(self, conversation) -> str | None:
        return None  # human handoff (B23) is not built yet

    def get_message_count(self, conversation) -> int:
        # Counted by the query (views._with_counts); a conversation just started has none
        return getattr(conversation, "message_count", 0)


class ConversationFilterSerializer(serializers.Serializer):
    """Query parameters of the history list (GET /v1/chat/conversations)."""

    status = serializers.ChoiceField(choices=Conversation.Status.choices, required=False)
    channel = serializers.ChoiceField(choices=Conversation.Channel.choices, required=False)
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


class MessageSerializer(serializers.ModelSerializer):
    conversation_id = serializers.UUIDField()
    sources = SourceSerializer(many=True)
    agent = serializers.SerializerMethodField()
    input_type = serializers.SerializerMethodField()
    audio_id = serializers.SerializerMethodField()

    class Meta:
        model = Message
        fields = [
            "id",
            "conversation_id",
            "role",
            "content",
            "sources",
            "agent",
            "created_at",
            "input_type",
            "audio_id",
        ]

    def get_agent(self, message) -> dict | None:
        return None

    def get_input_type(self, message) -> str:
        return "text"

    def get_audio_id(self, message) -> str | None:
        return None


class SendMessageRequestSerializer(serializers.Serializer):
    conversation_id = serializers.UUIDField()
    content = serializers.CharField(max_length=4000, trim_whitespace=True)


class ChatReplySerializer(serializers.Serializer):
    user_message = MessageSerializer()
    answer = MessageSerializer()
    escalated = serializers.BooleanField()
