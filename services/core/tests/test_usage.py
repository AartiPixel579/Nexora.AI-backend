"""B31 usage analytics and quotas (decision 0021).

"Done when": the analytics API returns correct numbers for a test tenant; going over a
limit is blocked (core answers allowed: false; chat-service then refuses with 429).
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from django.core.management import CommandError, call_command
from django.test import override_settings
from django.utils import timezone

from audit.models import AuditEvent
from platform_common.tenancy.db import tenant_transaction
from tenants.models import Tenant
from usage.models import UsageCounter, UsageEvent
from usage.plans import limit_for, month_of

pytestmark = pytest.mark.django_db

EVENTS = "/internal/v1/usage-events"
QUOTA = "/internal/v1/quota"
SUMMARY = "/v1/analytics/summary"
UNANSWERED = "/v1/analytics/unanswered-questions"
USAGE = "/v1/usage"
SMALL_PLANS = {"free": {"messages": 3}, "enterprise": {"messages": None}}


def make_written(tenant, question):
    from knowledge_candidates.models import KnowledgeCandidate
    from platform_common.tenancy.db import tenant_transaction

    with tenant_transaction(tenant.tenant.id):
        return KnowledgeCandidate.objects.create(
            tenant=tenant.tenant, origin="written", question=question, answer="Yes."
        )


def event(type_="message", value=1, when=None, **extra):
    return {
        "type": type_,
        "value": value,
        "occurred_at": (when or timezone.now()).isoformat(),
        **extra,
    }


def send(client, *events):
    return client.post(EVENTS, {"events": list(events)}, format="json")


def set_tenant(tenant, **fields):
    with tenant_transaction(tenant.tenant.id):
        Tenant.objects.filter(id=tenant.tenant.id).update(**fields)


def joined_last_month(tenant):
    """Not in the first (shorter) month: the plan's full limit applies."""
    set_tenant(tenant, created_at=month_of(timezone.now()).start - timedelta(days=10))


def stored(tenant, **filters):
    with tenant_transaction(tenant.tenant.id):
        return list(UsageEvent.objects.filter(**filters))


def last_month():
    return month_of(timezone.now()).start - timedelta(days=1)


# ---------------------------------------------------------------------
# Receiving events
# ---------------------------------------------------------------------
def test_events_are_stored_for_the_tenant_in_the_token(tenant_a, tenant_b, chat_service_as):
    conversation = str(uuid.uuid4())

    response = send(
        chat_service_as(tenant_a),
        event(conversation_id=conversation),
        event("llm_tokens", 1200, metadata={"input": 1000, "output": 200, "model": "x"}),
        event("response_time_ms", 850),
    )

    assert response.status_code == 202, response.content
    assert response.json() == {"accepted": 3}
    assert len(stored(tenant_a)) == 3
    assert stored(tenant_b) == []
    (message,) = stored(tenant_a, type="message")
    assert (str(message.conversation_id), message.source) == (conversation, "chat-service")


def test_messages_and_tokens_raise_this_months_counters(tenant_a, chat_service_as):
    client = chat_service_as(tenant_a)
    send(client, event(), event(), event("llm_tokens", 500))
    send(client, event("llm_tokens", 250), event("escalation"))

    with tenant_transaction(tenant_a.tenant.id):
        counters = dict(UsageCounter.objects.values_list("metric", "used"))
    assert counters == {"messages": 2, "llm_tokens": 750}


def test_an_event_counts_in_the_month_it_happened(tenant_a, chat_service_as):
    send(chat_service_as(tenant_a), event(when=last_month()))

    with tenant_transaction(tenant_a.tenant.id):
        (counter,) = UsageCounter.objects.all()
    assert counter.period_start == month_of(last_month()).start.date()


def test_any_of_our_services_may_report(tenant_a, chat_service_as):
    response = send(chat_service_as(tenant_a, service="voice-service"), event())

    assert response.status_code == 202
    assert stored(tenant_a)[0].source == "voice-service"


def test_a_clock_far_ahead_counts_as_now(tenant_a, chat_service_as):
    send(chat_service_as(tenant_a), event(when=timezone.now() + timedelta(days=40)))

    assert stored(tenant_a)[0].occurred_at <= timezone.now()


def test_an_unanswered_question_is_stored_masked(tenant_a, chat_service_as):
    question = "Can you mail the bill to ravi.kumar@gmail.com?"

    send(chat_service_as(tenant_a), event("unanswered_question", metadata={"question": question}))

    (row,) = stored(tenant_a)
    assert "ravi.kumar@gmail.com" not in row.question
    assert "<EMAIL_ADDRESS_1>" in row.question
    assert "question" not in row.metadata


@pytest.mark.parametrize(
    "events",
    [
        [],
        [event()] * 101,
        [event("message", 2)],  # one message is 1
        [event("escalation", 3)],
        [event("llm_tokens", 10.5)],  # tokens are whole
        [event("llm_tokens", -5)],
        [event("unknown_type")],
        [{"type": "message", "value": 1}],  # no occurred_at
    ],
    ids=["empty", "101", "message-2", "escalation-3", "half-token", "negative", "type", "time"],
)
def test_wrong_events_are_refused_and_nothing_is_stored(tenant_a, chat_service_as, events):
    response = chat_service_as(tenant_a).post(EVENTS, {"events": events}, format="json")

    assert response.status_code == 400
    assert stored(tenant_a) == []


# ---------------------------------------------------------------------
# Quotas: going over the limit is blocked
# ---------------------------------------------------------------------
@override_settings(USAGE_PLANS=SMALL_PLANS)
def test_below_the_limit_is_allowed_and_at_the_limit_blocked(tenant_a, chat_service_as):
    joined_last_month(tenant_a)
    client = chat_service_as(tenant_a)
    send(client, event(), event())

    before = client.get(QUOTA, {"metric": "messages"}).json()
    send(client, event())
    after = client.get(QUOTA, {"metric": "messages"}).json()

    assert (before["limit"], before["used"], before["remaining"], before["allowed"]) == (
        3,
        2,
        1,
        True,
    )
    assert (after["used"], after["remaining"], after["allowed"]) == (3, 0, False)
    period = month_of(timezone.now())
    assert after["period_start"].startswith(period.start.date().isoformat())
    assert after["period_end"].startswith(period.end.date().isoformat())


@override_settings(USAGE_PLANS=SMALL_PLANS)
def test_last_months_usage_does_not_count_now(tenant_a, chat_service_as):
    joined_last_month(tenant_a)
    client = chat_service_as(tenant_a)
    send(client, *[event(when=last_month())] * 5)

    quota = client.get(QUOTA, {"metric": "messages"}).json()

    assert (quota["used"], quota["allowed"]) == (0, True)


@override_settings(USAGE_PLANS=SMALL_PLANS)
def test_another_companys_usage_does_not_count(tenant_a, tenant_b, chat_service_as):
    joined_last_month(tenant_a)
    send(chat_service_as(tenant_b), *[event()] * 5)

    quota = chat_service_as(tenant_a).get(QUOTA, {"metric": "messages"}).json()

    assert (quota["used"], quota["allowed"]) == (0, True)


@override_settings(USAGE_PLANS=SMALL_PLANS)
def test_an_unlimited_plan_is_never_blocked(tenant_a, chat_service_as):
    set_tenant(tenant_a, plan="enterprise")
    client = chat_service_as(tenant_a)
    send(client, *[event()] * 10)

    quota = client.get(QUOTA, {"metric": "messages"}).json()

    assert (quota["limit"], quota["remaining"], quota["used"], quota["allowed"]) == (
        None,
        None,
        10,
        True,
    )


def test_tokens_are_counted_but_never_blocked(tenant_a, chat_service_as):
    client = chat_service_as(tenant_a)
    send(client, event("llm_tokens", 10_000_000))

    quota = client.get(QUOTA, {"metric": "llm_tokens"}).json()

    assert (quota["limit"], quota["used"], quota["allowed"]) == (None, 10_000_000, True)


def test_an_unknown_metric_is_refused(tenant_a, chat_service_as):
    assert chat_service_as(tenant_a).get(QUOTA, {"metric": "stars"}).status_code == 400


# ---------------------------------------------------------------------
# Plans and periods
# ---------------------------------------------------------------------
def company(plan="free", joined=datetime(2026, 1, 1, tzinfo=UTC)):
    return SimpleNamespace(plan=plan, created_at=joined)


def test_the_period_is_the_calendar_month_in_utc():
    december = month_of(datetime(2026, 12, 20, 15, 0, tzinfo=UTC))

    assert december.start == datetime(2026, 12, 1, tzinfo=UTC)
    assert december.end == datetime(2027, 1, 1, tzinfo=UTC)
    assert december.days == 31
    # 04:00 on 1 December in India is still 30 November (22:30) in UTC
    india = timezone.get_fixed_timezone(330)
    assert month_of(datetime(2026, 12, 1, 4, 0, tzinfo=india)).start.month == 11


def test_the_first_month_limit_is_reduced_to_the_days_left():
    december = month_of(datetime(2026, 12, 20, tzinfo=UTC))

    # Joined on 20 December: 12 of 31 days -> ceil(500 * 12 / 31) = 194
    assert (
        limit_for(company(joined=datetime(2026, 12, 20, 9, 0, tzinfo=UTC)), "messages", december)
        == 194
    )
    assert limit_for(company(joined=datetime(2026, 12, 1, tzinfo=UTC)), "messages", december) == 500
    # The next month: the full limit again
    january = month_of(datetime(2027, 1, 5, tzinfo=UTC))
    assert limit_for(company(joined=datetime(2026, 12, 20, tzinfo=UTC)), "messages", january) == 500


def test_the_plan_limits_come_from_settings():
    december = month_of(datetime(2026, 12, 5, tzinfo=UTC))

    assert limit_for(company("starter"), "messages", december) == 5_000
    assert limit_for(company("pro"), "messages", december) == 50_000
    assert limit_for(company("enterprise"), "messages", december) is None
    assert limit_for(company("free"), "llm_tokens", december) is None  # only counted
    assert limit_for(company("unknown-plan"), "messages", december) == 500  # like free


def test_set_plan_changes_the_plan_and_is_audited(tenant_a):
    call_command("set_plan", str(tenant_a.tenant.id), "pro")

    with tenant_transaction(tenant_a.tenant.id):
        assert Tenant.objects.get(id=tenant_a.tenant.id).plan == "pro"
        audit = AuditEvent.objects.get(action="tenant.plan_changed")
    assert audit.metadata == {"from": "free", "to": "pro"}


def test_set_plan_refuses_unknown_plans_and_companies(tenant_a):
    with pytest.raises(CommandError):
        call_command("set_plan", str(tenant_a.tenant.id), "platinum")
    with pytest.raises(CommandError):
        call_command("set_plan", str(uuid.uuid4()), "pro")


# ---------------------------------------------------------------------
# Analytics API: correct numbers for a test tenant
# ---------------------------------------------------------------------
def test_the_summary_adds_up_the_months_events(tenant_a, tenant_b, chat_service_as, login_as):
    one, two = str(uuid.uuid4()), str(uuid.uuid4())
    send(
        chat_service_as(tenant_a),
        event(conversation_id=one),
        event(conversation_id=one),
        event(conversation_id=two),
        event("llm_tokens", 1000),
        event("llm_tokens", 500),
        event("response_time_ms", 200),
        event("response_time_ms", 400),
        event("unanswered_question", metadata={"question": "Do you ship to Nepal?"}),
        event("unanswered_question", metadata={"question": "Do you ship to Nepal?"}),
        event("escalation"),
        event(when=last_month()),  # an earlier month
    )
    send(chat_service_as(tenant_b), *[event()] * 7)  # another company

    summary = login_as(tenant_a.owner).get(SUMMARY).json()

    assert summary == {
        "messages": 3,
        "conversations": 2,
        "llm_tokens": 1500,
        "avg_response_time_ms": 300.0,
        "unanswered_questions": 2,
        "escalations": 1,
        "answer_rate": 0.333,  # 1 of 3 messages answered (decision 0038)
    }


def test_the_summary_covers_the_chosen_period(tenant_a, chat_service_as, login_as):
    old = last_month()
    send(chat_service_as(tenant_a), event(when=old), event(when=old), event())
    period = month_of(old)

    summary = login_as(tenant_a.owner).get(
        SUMMARY, {"from": period.start.isoformat(), "to": period.end.isoformat()}
    )

    assert summary.json()["messages"] == 2


def test_an_empty_month_gives_zeros(tenant_a, login_as):
    summary = login_as(tenant_a.owner).get(SUMMARY).json()

    assert summary["messages"] == 0
    assert summary["avg_response_time_ms"] is None
    assert summary["answer_rate"] is None


def test_from_must_be_before_to(tenant_a, login_as):
    now = timezone.now().isoformat()

    response = login_as(tenant_a.owner).get(SUMMARY, {"from": now, "to": now})

    assert response.status_code == 400


def test_unanswered_questions_are_grouped_most_frequent_first(tenant_a, chat_service_as, login_as):
    def asked(question):
        return event("unanswered_question", metadata={"question": question})

    send(
        chat_service_as(tenant_a),
        asked("Do you ship to Nepal?"),
        asked("do you  ship to NEPAL?"),  # the same question
        asked("Do you ship to Nepal?"),
        asked("Is there a student discount?"),
    )

    body = login_as(tenant_a.owner).get(UNANSWERED).json()

    assert body["total"] == 2
    first, second = body["items"]
    assert (first["count"], second["count"]) == (3, 1)
    assert first["question"].casefold().startswith("do you")
    assert second["question"] == "Is there a student discount?"
    assert first["last_asked_at"]


def test_each_unanswered_question_says_if_it_has_a_learned_answer(
    tenant_a, chat_service_as, login_as
):
    # decision 0037: nobody answers the same question twice
    def asked(question):
        return event("unanswered_question", metadata={"question": question})

    send(chat_service_as(tenant_a), asked("Do you ship to Nepal?"), asked("Is it free?"))
    editor = login_as(tenant_a.users["knowledge_editor"])  # editors may see them now
    written = editor.post(
        "/v1/knowledge-candidates",
        {"question": "do you ship to  nepal?", "answer": "Yes, in 5 days."},
        format="json",
    )
    assert written.status_code == 201, written.content

    body = editor.get(UNANSWERED).json()

    by_question = {item["question"]: item["learned_answer"] for item in body["items"]}
    assert by_question["Do you ship to Nepal?"] == {
        "id": written.json()["id"],
        "status": "pending",
    }
    assert by_question["Is it free?"] is None


def test_hidden_learned_answers_are_not_linked(tenant_a, chat_service_as, login_as, settings):
    send(
        chat_service_as(tenant_a),
        event("unanswered_question", metadata={"question": "Is it free?"}),
    )
    make_written(tenant_a, "Is it free?")
    settings.HIDDEN_FEATURES = ["learned_answers"]

    body = login_as(tenant_a.owner).get(UNANSWERED).json()

    assert body["items"][0]["learned_answer"] is None


def test_agents_do_not_see_unanswered_questions(tenant_a, login_as):
    assert login_as(tenant_a.agent).get(UNANSWERED).status_code == 403


def test_usage_shows_the_plan_and_this_months_numbers(tenant_a, chat_service_as, login_as):
    joined_last_month(tenant_a)
    send(chat_service_as(tenant_a), event(), event(), event("llm_tokens", 900))

    body = login_as(tenant_a.users["viewer"]).get(USAGE).json()

    assert body["plan"] == "free"
    assert body["metrics"] == [
        {"metric": "messages", "limit": 500, "used": 2, "remaining": 498},
        {"metric": "llm_tokens", "limit": None, "used": 900, "remaining": None},
    ]
    assert body["period_start"].startswith(month_of(timezone.now()).start.date().isoformat())


# ---------------------------------------------------------------------
# Decision 0038: counts per day for the Analytics chart
# ---------------------------------------------------------------------
DAILY = "/v1/analytics/daily"


def test_daily_counts_list_every_day_of_the_period(tenant_a, tenant_b, chat_service_as, login_as):
    one, two = str(uuid.uuid4()), str(uuid.uuid4())
    day1 = datetime(2026, 12, 1, 10, tzinfo=UTC)
    day3 = datetime(2026, 12, 3, 10, tzinfo=UTC)
    send(
        chat_service_as(tenant_a),
        event(when=day1, conversation_id=one),
        event(when=day1, conversation_id=one),
        event(when=day1, conversation_id=two),
        event("unanswered_question", when=day1, metadata={"question": "Nepal?"}),
        event(when=day3, conversation_id=two),
    )
    send(chat_service_as(tenant_b), event(when=day1))  # another company

    daily = login_as(tenant_a.owner).get(
        DAILY, {"from": "2026-12-01T00:00:00Z", "to": "2026-12-04T00:00:00Z"}
    )

    assert daily.status_code == 200, daily.content
    assert daily.json() == {
        "timezone": "UTC",
        "items": [
            {"date": "2026-12-01", "conversations": 2, "messages": 3, "unanswered_questions": 1},
            {"date": "2026-12-02", "conversations": 0, "messages": 0, "unanswered_questions": 0},
            {"date": "2026-12-03", "conversations": 1, "messages": 1, "unanswered_questions": 0},
        ],
    }


def test_daily_counts_use_the_time_zone(tenant_a, chat_service_as, login_as):
    # 20:00 UTC on Dec 1 is already Dec 2 in India
    send(chat_service_as(tenant_a), event(when=datetime(2026, 12, 1, 20, tzinfo=UTC)))

    daily = (
        login_as(tenant_a.owner)
        .get(
            DAILY,
            {"from": "2026-12-01T00:00:00Z", "to": "2026-12-02T23:00:00Z", "tz": "Asia/Kolkata"},
        )
        .json()
    )

    assert daily["timezone"] == "Asia/Kolkata"
    assert {item["date"]: item["messages"] for item in daily["items"]} == {
        "2026-12-01": 0,
        "2026-12-02": 1,
        "2026-12-03": 0,
    }


def test_daily_counts_take_a_utc_offset(tenant_a, chat_service_as, login_as):
    """The dashboard sends "+05:30": servers without time zone data (slim images) still
    count the days right (Aarti's laptop answered "Unknown time zone" for Asia/Calcutta)."""
    send(chat_service_as(tenant_a), event(when=datetime(2026, 12, 1, 20, tzinfo=UTC)))

    daily = login_as(tenant_a.owner).get(
        DAILY,
        {"from": "2026-12-01T00:00:00Z", "to": "2026-12-02T23:00:00Z", "tz": "+05:30"},
    )

    assert daily.status_code == 200, daily.content
    body = daily.json()
    assert body["timezone"] == "+05:30"
    assert {item["date"]: item["messages"] for item in body["items"]}["2026-12-02"] == 1
    behind = (
        login_as(tenant_a.owner)
        .get(
            DAILY,
            {"from": "2026-12-01T00:00:00Z", "to": "2026-12-02T23:00:00Z", "tz": "-04:00"},
        )
        .json()
    )
    assert {item["date"]: item["messages"] for item in behind["items"]}["2026-12-01"] == 1


@pytest.mark.parametrize(
    "params",
    [
        {"tz": "Mars/Base"},
        {"tz": "+25:00"},
        {"tz": "+05:99"},
        {"tz": "5:30"},
        {"from": "2026-01-01T00:00:00Z", "to": "2026-12-01T00:00:00Z"},
    ],
)
def test_daily_counts_refuse_a_bad_time_zone_or_a_long_period(tenant_a, login_as, params):
    response = login_as(tenant_a.owner).get(DAILY, params)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "validation_error"
