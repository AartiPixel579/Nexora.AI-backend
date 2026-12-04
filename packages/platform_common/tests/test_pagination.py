"""Tests for platform_common.pagination: {items, page, page_size, total}."""

import pytest

from platform_common.pagination import PagePagination
from tests.pagination_urls import NumberListView

pytestmark = pytest.mark.urls("tests.pagination_urls")


def numbers(response):
    return [item["n"] for item in response.json()["items"]]


def test_defaults_are_page_1_and_20_items(client):
    response = client.get("/numbers/")

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"items", "page", "page_size", "total"}
    assert (body["page"], body["page_size"], body["total"]) == (1, 20, 57)
    assert numbers(response) == list(range(1, 21))


def test_second_page(client):
    response = client.get("/numbers/?page=2&page_size=10")

    assert numbers(response) == list(range(11, 21))
    assert response.json()["page"] == 2


def test_last_page_can_be_shorter(client):
    response = client.get("/numbers/?page=3")

    assert numbers(response) == list(range(41, 58))


def test_page_after_the_last_one_is_empty_not_an_error(client):
    response = client.get("/numbers/?page=99")

    assert response.status_code == 200
    assert response.json()["items"] == []
    assert response.json()["total"] == 57


def test_page_size_100_is_allowed(client):
    response = client.get("/numbers/?page_size=100")

    assert len(numbers(response)) == 57


@pytest.mark.parametrize(
    "query, field",
    [
        ("page=0", "page"),
        ("page=-1", "page"),
        ("page=abc", "page"),
        ("page_size=0", "page_size"),
        ("page_size=101", "page_size"),
        ("page_size=1.5", "page_size"),
    ],
)
def test_invalid_values_are_a_validation_error(client, query, field):
    response = client.get(f"/numbers/?{query}")

    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    assert list(error["details"]) == [field]


def test_both_invalid_values_are_reported_together(client):
    response = client.get("/numbers/?page=0&page_size=500")

    assert set(response.json()["error"]["details"]) == {"page", "page_size"}


def test_openapi_response_schema_matches_the_contract():
    schema = PagePagination().get_paginated_response_schema({"type": "object"})

    assert schema["required"] == ["items", "page", "page_size", "total"]
    assert schema["properties"]["page_size"]["maximum"] == 100


def test_openapi_query_parameters():
    names = [p["name"] for p in PagePagination().get_schema_operation_parameters(NumberListView())]

    assert names == ["page", "page_size"]
