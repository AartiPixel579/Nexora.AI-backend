from rest_framework import serializers


class NotificationSerializer(serializers.Serializer):
    id = serializers.CharField()
    kind = serializers.ChoiceField(
        choices=[
            "source_waiting",
            "request_waiting",
            "candidate_waiting",
            "version_approved",
            "version_rejected",
            "version_ready",
            "version_failed",
            "request_approved",
            "request_rejected",
            "source_removal_soon",
        ]
    )
    text = serializers.CharField()
    link = serializers.CharField()
    at = serializers.DateTimeField()
    unread = serializers.BooleanField()


class NotificationsSerializer(serializers.Serializer):
    count = serializers.IntegerField()
    items = NotificationSerializer(many=True)
