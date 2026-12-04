"""Pagination for every list endpoint (B06 - Kiran).

The contract (docs/openapi/README.md, section "Pagination"):
    GET /v1/users?page=2&page_size=20
    -> {"items": [...], "page": 2, "page_size": 20, "total": 57}

- page: from 1, default 1. A page after the last one returns empty items (not an error).
- page_size: 1 to 100, default 20.
- Any other value (0, -1, 101, "abc") -> 400 validation_error with the field in details.

Use in a view:
    from platform_common.pagination import PagePagination

    class UserListView(ListAPIView):
        pagination_class = PagePagination
"""

from __future__ import annotations

from rest_framework.exceptions import ValidationError
from rest_framework.pagination import BasePagination
from rest_framework.response import Response

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100


class PagePagination(BasePagination):
    page_query_param = "page"
    page_size_query_param = "page_size"
    default_page_size = DEFAULT_PAGE_SIZE
    max_page_size = MAX_PAGE_SIZE

    def paginate_queryset(self, queryset, request, view=None):
        errors = {}
        self.page = self._read_int(request, self.page_query_param, 1, None, errors)
        self.page_size = self._read_int(
            request, self.page_size_query_param, self.default_page_size, self.max_page_size, errors
        )
        if errors:
            raise ValidationError(errors)

        self.total = _count(queryset)
        start = (self.page - 1) * self.page_size
        return list(queryset[start : start + self.page_size])

    def get_paginated_response(self, data):
        return Response(
            {
                "items": data,
                "page": self.page,
                "page_size": self.page_size,
                "total": self.total,
            }
        )

    @staticmethod
    def _read_int(request, name, default, maximum, errors) -> int:
        raw = request.query_params.get(name)
        if raw is None or raw == "":
            return default
        try:
            value = int(raw)
        except ValueError:
            value = 0
        if value < 1 or (maximum is not None and value > maximum):
            limit = f"between 1 and {maximum}" if maximum else "at least 1"
            errors[name] = [f"Must be a whole number {limit}."]
            return default
        return value

    # -----------------------------------------------------------------
    # OpenAPI (drf-spectacular): the query parameters and the response shape
    # -----------------------------------------------------------------
    def get_schema_operation_parameters(self, view):
        return [
            {
                "name": self.page_query_param,
                "required": False,
                "in": "query",
                "description": "Page number, starting at 1.",
                "schema": {"type": "integer", "minimum": 1, "default": 1},
            },
            {
                "name": self.page_size_query_param,
                "required": False,
                "in": "query",
                "description": "Items per page.",
                "schema": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": self.max_page_size,
                    "default": self.default_page_size,
                },
            },
        ]

    def get_paginated_response_schema(self, schema):
        return {
            "type": "object",
            "required": ["items", "page", "page_size", "total"],
            "properties": {
                "items": schema,
                "page": {"type": "integer", "minimum": 1},
                "page_size": {"type": "integer", "minimum": 1, "maximum": self.max_page_size},
                "total": {"type": "integer", "minimum": 0},
            },
        }


def _count(queryset) -> int:
    """QuerySet.count() runs SELECT COUNT(*); a plain list uses len()."""
    try:
        return queryset.count()
    except (AttributeError, TypeError):
        return len(queryset)
