"""URLs used ONLY by test_pagination.py: a list endpoint over 57 numbers."""

from django.urls import path
from rest_framework import serializers
from rest_framework.generics import ListAPIView

from platform_common.pagination import PagePagination


class NumberSerializer(serializers.Serializer):
    n = serializers.IntegerField()


class NumberListView(ListAPIView):
    authentication_classes = []
    permission_classes = []
    pagination_class = PagePagination
    serializer_class = NumberSerializer

    def get_queryset(self):
        return [{"n": n} for n in range(1, 58)]  # 57 items


urlpatterns = [
    path("numbers/", NumberListView.as_view()),
]
