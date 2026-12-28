"""B25 Learning from agent answers - "Done when": approve -> re-index works; rejected or
personal answers never reach search. Contract: docs/openapi/core.yaml (Knowledge candidates).

"Reaching search" starts with a learned_answer knowledge source and an ingestion job for
the worker. So: approved -> exactly one source + one job; rejected or personal -> none.
(The worker turns the source into searchable chunks in B16.)
"""

import uuid

import pytest
from django.db import IntegrityError

from knowledge.models import KnowledgeSource
from knowledge_candidates.models import KnowledgeCandidate
from platform_common.tenancy.db import tenant_transaction
from tests.conftest import make_candidate, make_ticket, reload_candidate, source_by_id

pytestmark = pytest.mark.django_db

URL = "/v1/knowledge-candidates"
PHONE = "98765 43210"


def error_code(response):
    return response.json()["error"]["code"]


def candidates_of(tenant):
    with tenant_transaction(tenant.tenant.id):
        return list(KnowledgeCandidate.objects.order_by("created_at", "id"))


def learned_sources_of(tenant):
    with tenant_transaction(tenant.tenant.id):
        return list(KnowledgeSource.objects.filter(type="learned_answer"))


def handled_ticket(tenant, login_as, replies=("Open Settings and click Reset password.",), **kw):
    """A ticket the tenant's agent has answered; returns (ticket, agent's client)."""
    values = {"assignee": tenant.agent, "summary": "How do I reset my password?"}
    values.update(kw)
    ticket = make_ticket(tenant, **values)
    client = login_as(tenant.agent)
    for message in replies:
        response = client.post(
            f"/v1/tickets/{ticket.id}/replies",
            {"message": message, "used_suggestion": False},
            format="json",
        )
        assert response.status_code == 201, response.content
    return ticket, client


def resolve(client, ticket, offer=True, case_specific=False):
    response = client.post(
        f"/v1/tickets/{ticket.id}/resolve",
        {"offer_as_knowledge": offer, "case_specific": case_specific},
        format="json",
    )
    assert response.status_code == 200, response.content
    return response


# ---------------------------------------------------------------------
# "Done when": approve -> a learned answer is queued for (re-)indexing
# ---------------------------------------------------------------------
def test_full_flow_resolve_offer_review_approve(
    tenant_a, login_as, worker_as, sent_jobs, django_capture_on_commit_callbacks
):
    ticket, agent = handled_ticket(tenant_a, login_as)
    resolve(agent, ticket)

    # A knowledge editor finds it in the review list
    editor = login_as(tenant_a.users["knowledge_editor"])
    listed = editor.get(URL, {"status": "pending"})
    assert listed.status_code == 200
    assert listed.json()["total"] == 1
    candidate = listed.json()["items"][0]
    assert candidate["ticket_id"] == str(ticket.id)
    assert candidate["conversation_id"] == str(ticket.conversation_id)
    assert candidate["question"] == "How do I reset my password?"
    assert candidate["answer"] == "Open Settings and click Reset password."
    assert candidate["status"] == "pending"
    assert candidate["contains_personal_data"] is False
    assert candidate["personal_data_types"] == []
    assert candidate["knowledge_source_id"] is None
    assert candidate["reviewed_by"] is None
    assert candidate["reviewed_at"] is None

    assert candidate["answered_by"]["id"] == str(tenant_a.agent.id)  # who resolved it

    # ... but only an owner or admin approves it (0013 update)
    refused = editor.post(f"{URL}/{candidate['id']}/approve", {"note": "Good one"})
    assert refused.status_code == 403
    admin = login_as(tenant_a.users["admin"])
    with django_capture_on_commit_callbacks(execute=True):
        approved = admin.post(f"{URL}/{candidate['id']}/approve", {"note": "Good one"})
    assert approved.status_code == 200, approved.content
    body = approved.json()
    assert body["status"] == "approved"
    assert body["review_note"] == "Good one"
    assert body["reviewed_by"]["id"] == str(tenant_a.users["admin"].id)
    assert body["reviewed_at"] is not None

    # A learned_answer source, straight to "approved", created by the system
    source = source_by_id(tenant_a, body["knowledge_source_id"])
    assert source.type == "learned_answer"
    assert source.status == "approved"
    assert source.name == "How do I reset my password?"
    assert source.content == {
        "question": "How do I reset my password?",
        "answer": "Open Settings and click Reset password.",
    }
    assert source.created_by_id is None
    assert source.approved_by_id == tenant_a.users["admin"].id

    # One ingestion job, exactly as in docs/contracts/celery-tasks.md (priority queue:
    # this tenant has nothing searchable yet, decision 0015)
    assert sent_jobs == [
        (
            "ingestion.ingest_source",
            {"tenant_id": str(tenant_a.tenant.id), "source_id": str(source.id), "version": 1},
            "ingestion-priority",
        )
    ]
    # The worker gets the question and answer from the internal endpoint
    internal = worker_as(tenant_a).get(f"/internal/v1/knowledge-sources/{source.id}")
    assert internal.status_code == 200
    assert internal.json()["content"] == source.content

    # The learned answer is listed with the other sources
    sources = login_as(tenant_a.owner).get("/v1/knowledge-sources").json()["items"]
    assert [s["type"] for s in sources] == ["learned_answer"]


def test_get_one_candidate(tenant_a, login_as):
    candidate = make_candidate(tenant_a)

    response = login_as(tenant_a.owner).get(f"{URL}/{candidate.id}")

    assert response.status_code == 200
    assert response.json()["id"] == str(candidate.id)
    assert response.json()["question"] == candidate.question


# ---------------------------------------------------------------------
# When a candidate is created
# ---------------------------------------------------------------------
@pytest.mark.parametrize(
    "offer, case_specific", [(False, False), (False, True), (True, True)], ids=str
)
def test_no_candidate_unless_offered_and_not_case_specific(
    tenant_a, login_as, offer, case_specific
):
    ticket, agent = handled_ticket(tenant_a, login_as)

    resolve(agent, ticket, offer=offer, case_specific=case_specific)

    assert candidates_of(tenant_a) == []


def test_no_candidate_when_the_agent_never_replied(tenant_a, login_as):
    ticket, agent = handled_ticket(tenant_a, login_as, replies=())

    resolve(agent, ticket)

    assert candidates_of(tenant_a) == []


def test_all_replies_become_the_answer_in_order(tenant_a, login_as):
    ticket, agent = handled_ticket(
        tenant_a, login_as, replies=("Open Settings.", "Then click Reset password.")
    )

    resolve(agent, ticket)

    [candidate] = candidates_of(tenant_a)
    assert candidate.answer == "Open Settings.\n\nThen click Reset password."


def test_without_an_ai_summary_the_question_starts_empty(tenant_a, login_as):
    ticket, agent = handled_ticket(tenant_a, login_as, summary=None)

    resolve(agent, ticket)

    [candidate] = candidates_of(tenant_a)
    assert candidate.question == ""


def test_resolving_again_updates_the_pending_candidate(tenant_a, login_as):
    ticket, agent = handled_ticket(tenant_a, login_as, replies=("First answer.",))
    resolve(agent, ticket)

    assert agent.post(f"/v1/tickets/{ticket.id}/reopen", {}, format="json").status_code == 200
    agent.post(
        f"/v1/tickets/{ticket.id}/replies",
        {"message": "Better answer.", "used_suggestion": False},
        format="json",
    )
    resolve(agent, ticket)

    [candidate] = candidates_of(tenant_a)
    assert candidate.status == "pending"
    assert candidate.answer == "First answer.\n\nBetter answer."


def test_after_a_review_resolving_again_makes_a_new_candidate(tenant_a, login_as):
    ticket, agent = handled_ticket(tenant_a, login_as)
    resolve(agent, ticket)
    [first] = candidates_of(tenant_a)
    login_as(tenant_a.owner).post(f"{URL}/{first.id}/reject")

    agent.post(f"/v1/tickets/{ticket.id}/reopen", {}, format="json")
    resolve(agent, ticket)

    assert [c.status for c in candidates_of(tenant_a)] == ["rejected", "pending"]


def test_a_ticket_has_at_most_one_pending_candidate(tenant_a):
    candidate = make_candidate(tenant_a)

    with pytest.raises(IntegrityError):
        make_candidate(tenant_a, ticket=candidate.ticket)


# ---------------------------------------------------------------------
# "Done when": personal answers never reach search
# ---------------------------------------------------------------------
def test_personal_data_in_a_reply_is_flagged_and_never_stored(tenant_a, login_as):
    ticket, agent = handled_ticket(tenant_a, login_as, replies=(f"Call us on {PHONE}.",))

    resolve(agent, ticket)

    [candidate] = candidates_of(tenant_a)
    assert PHONE not in candidate.answer
    assert "<PHONE_NUMBER_1>" in candidate.answer
    assert candidate.contains_personal_data is True
    assert candidate.personal_data_types == ["PHONE_NUMBER"]


def test_personal_data_blocks_approval_until_it_is_edited_out(
    tenant_a, login_as, sent_jobs, django_capture_on_commit_callbacks
):
    candidate = make_candidate(tenant_a, answer="Call <PHONE_NUMBER_1> for a refund.")
    editor = login_as(tenant_a.users["knowledge_editor"])
    owner = login_as(tenant_a.owner)

    with django_capture_on_commit_callbacks(execute=True):
        refused = owner.post(f"{URL}/{candidate.id}/approve")
    assert refused.status_code == 422
    assert error_code(refused) == "personal_data_detected"
    assert refused.json()["error"]["details"] == {"personal_data_types": ["PHONE_NUMBER"]}
    assert reload_candidate(candidate).status == "pending"
    assert learned_sources_of(tenant_a) == []
    assert sent_jobs == []

    edited = editor.patch(
        f"{URL}/{candidate.id}", {"answer": "Call our helpline for a refund."}, format="json"
    )
    assert edited.status_code == 200
    assert edited.json()["contains_personal_data"] is False
    assert edited.json()["personal_data_types"] == []

    with django_capture_on_commit_callbacks(execute=True):
        approved = owner.post(f"{URL}/{candidate.id}/approve")
    assert approved.status_code == 200
    assert len(learned_sources_of(tenant_a)) == 1
    assert len(sent_jobs) == 1


def test_approve_scans_again_even_if_the_saved_flag_says_clean(tenant_a, login_as):
    # E.g. saved before a privacy rule was added
    candidate = make_candidate(tenant_a, answer=f"Call {PHONE}.", contains_personal_data=False)

    response = login_as(tenant_a.owner).post(f"{URL}/{candidate.id}/approve")

    assert response.status_code == 422
    assert learned_sources_of(tenant_a) == []


def test_edited_text_goes_through_the_privacy_layers(tenant_a, login_as):
    candidate = make_candidate(tenant_a)

    response = login_as(tenant_a.owner).patch(
        f"{URL}/{candidate.id}",
        {"question": "Where is my order?", "answer": f"I'll call you on {PHONE}."},
        format="json",
    )

    assert response.status_code == 200
    body = response.json()
    assert body["question"] == "Where is my order?"
    assert PHONE not in body["answer"]
    assert body["contains_personal_data"] is True
    assert PHONE not in reload_candidate(candidate).answer


def test_the_review_note_goes_through_the_privacy_layers(tenant_a, login_as):
    candidate = make_candidate(tenant_a)

    response = login_as(tenant_a.owner).post(
        f"{URL}/{candidate.id}/reject", {"note": f"Customer said call {PHONE}"}
    )

    assert response.status_code == 200
    assert PHONE not in response.json()["review_note"]


# ---------------------------------------------------------------------
# "Done when": rejected answers never reach search
# ---------------------------------------------------------------------
def test_reject_creates_nothing(tenant_a, login_as, sent_jobs, django_capture_on_commit_callbacks):
    candidate = make_candidate(tenant_a)
    admin = login_as(tenant_a.users["admin"])

    with django_capture_on_commit_callbacks(execute=True):
        response = admin.post(f"{URL}/{candidate.id}/reject", {"note": "Too specific"})

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "rejected"
    assert body["review_note"] == "Too specific"
    assert body["knowledge_source_id"] is None
    assert body["reviewed_by"]["id"] == str(tenant_a.users["admin"].id)
    assert learned_sources_of(tenant_a) == []
    assert sent_jobs == []


@pytest.mark.parametrize("first", ["approve", "reject"])
@pytest.mark.parametrize(
    "method, action, body",
    [
        ("post", "/approve", {}),
        ("post", "/reject", {}),
        ("patch", "", {"answer": "New text"}),
    ],
    ids=["approve", "reject", "edit"],
)
def test_only_pending_candidates_can_be_changed(tenant_a, login_as, first, method, action, body):
    candidate = make_candidate(tenant_a)
    client = login_as(tenant_a.owner)
    assert client.post(f"{URL}/{candidate.id}/{first}").status_code == 200

    response = getattr(client, method)(f"{URL}/{candidate.id}{action}", body, format="json")

    assert response.status_code == 409
    assert error_code(response) == "conflict"
    assert len(learned_sources_of(tenant_a)) == (1 if first == "approve" else 0)


def test_approve_without_a_question_is_a_conflict(tenant_a, login_as):
    candidate = make_candidate(tenant_a, question="")
    client = login_as(tenant_a.owner)

    refused = client.post(f"{URL}/{candidate.id}/approve")
    assert refused.status_code == 409
    assert "question" in refused.json()["error"]["message"]

    client.patch(f"{URL}/{candidate.id}", {"question": "How do I log in?"}, format="json")
    assert client.post(f"{URL}/{candidate.id}/approve").status_code == 200


def test_a_long_question_is_cut_for_the_source_name(tenant_a, login_as):
    question = "Why " + "really " * 60 + "?"
    candidate = make_candidate(tenant_a, question=question)

    response = login_as(tenant_a.owner).post(f"{URL}/{candidate.id}/approve")

    source = source_by_id(tenant_a, response.json()["knowledge_source_id"])
    assert len(source.name) == 200
    assert source.name.endswith("...")
    assert source.content["question"] == question


# ---------------------------------------------------------------------
# Request checks and the list
# ---------------------------------------------------------------------
@pytest.mark.parametrize("body", [{}, {"question": ""}, {"answer": "   "}], ids=str)
def test_edit_needs_a_non_empty_question_or_answer(tenant_a, login_as, body):
    candidate = make_candidate(tenant_a)

    response = login_as(tenant_a.owner).patch(f"{URL}/{candidate.id}", body, format="json")

    assert response.status_code == 400
    assert error_code(response) == "validation_error"


def test_list_newest_first_with_a_status_filter(tenant_a, login_as):
    first = make_candidate(tenant_a)
    second = make_candidate(tenant_a)
    rejected = make_candidate(tenant_a)
    client = login_as(tenant_a.owner)
    client.post(f"{URL}/{rejected.id}/reject")

    every = client.get(URL).json()
    pending = client.get(URL, {"status": "pending"}).json()

    assert [c["id"] for c in every["items"]] == [str(rejected.id), str(second.id), str(first.id)]
    assert [c["id"] for c in pending["items"]] == [str(second.id), str(first.id)]


def test_list_has_pages(tenant_a, login_as):
    for _ in range(3):
        make_candidate(tenant_a)

    response = login_as(tenant_a.owner).get(URL, {"page": 2, "page_size": 2})

    assert response.json()["total"] == 3
    assert len(response.json()["items"]) == 1


def test_list_refuses_a_wrong_filter(tenant_a, login_as):
    response = login_as(tenant_a.owner).get(URL, {"status": "maybe"})

    assert response.status_code == 400


# ---------------------------------------------------------------------
# Tenant isolation
# ---------------------------------------------------------------------
@pytest.mark.parametrize(
    "method, action, body",
    [
        ("get", "", None),
        ("patch", "", {"answer": "Hacked"}),
        ("post", "/approve", {}),
        ("post", "/reject", {}),
    ],
    ids=["get", "edit", "approve", "reject"],
)
def test_another_companys_candidate_is_not_found(
    tenant_a, tenant_b, login_as, method, action, body
):
    theirs = make_candidate(tenant_b)

    response = getattr(login_as(tenant_a.owner), method)(
        f"{URL}/{theirs.id}{action}", body, format="json"
    )

    assert response.status_code == 404
    assert reload_candidate(theirs).status == "pending"
    assert learned_sources_of(tenant_b) == []


def test_the_list_shows_only_this_companys_candidates(tenant_a, tenant_b, login_as):
    mine = make_candidate(tenant_a)
    make_candidate(tenant_b)

    items = login_as(tenant_a.owner).get(URL).json()["items"]

    assert [c["id"] for c in items] == [str(mine.id)]


def test_an_unknown_id_is_not_found(tenant_a, login_as):
    response = login_as(tenant_a.owner).get(f"{URL}/{uuid.uuid4()}")

    assert response.status_code == 404


# ---------------------------------------------------------------------
# 0013 update: knowledge editors edit, owners and admins decide; who answered
# ---------------------------------------------------------------------
@pytest.mark.parametrize("action", ["approve", "reject"])
def test_a_knowledge_editor_cannot_approve_or_reject(tenant_a, login_as, action):
    candidate = make_candidate(tenant_a)
    editor = login_as(tenant_a.users["knowledge_editor"])

    response = editor.post(f"{URL}/{candidate.id}/{action}")

    assert response.status_code == 403
    assert reload_candidate(candidate).status == "pending"
    # ... but can still read and edit it
    assert editor.get(f"{URL}/{candidate.id}").status_code == 200
    edited = editor.patch(f"{URL}/{candidate.id}", {"answer": "Better text"}, format="json")
    assert edited.status_code == 200


def test_answered_by_is_who_resolved_it_and_follows_a_second_resolve(tenant_a, login_as):
    ticket, agent = handled_ticket(tenant_a, login_as)
    resolve(agent, ticket)
    [candidate] = candidates_of(tenant_a)
    assert candidate.answered_by_id == tenant_a.agent.id

    # The owner reopens it, answers again and resolves: the pending candidate follows
    owner = login_as(tenant_a.owner)
    assert owner.post(f"/v1/tickets/{ticket.id}/reopen").status_code == 200
    replied = owner.post(
        f"/v1/tickets/{ticket.id}/replies",
        {"message": "Use the Reset password link.", "used_suggestion": False},
        format="json",
    )
    assert replied.status_code == 201, replied.content
    resolve(owner, ticket)

    [candidate] = candidates_of(tenant_a)
    assert candidate.answered_by_id == tenant_a.owner.id


def test_older_candidates_have_no_answered_by(tenant_a, login_as):
    make_candidate(tenant_a)

    body = login_as(tenant_a.owner).get(URL).json()

    assert body["items"][0]["answered_by"] is None


# ---------------------------------------------------------------------
# Decision 0037: write an answer to an unanswered question
# ---------------------------------------------------------------------
WRITE = {"question": "Do you ship to Nepal?", "answer": "Yes, it takes about 5 days."}


@pytest.mark.parametrize("role", ["owner", "admin", "knowledge_editor"])
def test_a_written_answer_waits_for_review(tenant_a, login_as, role):
    user = tenant_a.owner if role == "owner" else tenant_a.users[role]

    response = login_as(user).post(URL, WRITE, format="json")

    assert response.status_code == 201, response.content
    body = response.json()
    assert body["origin"] == "written"
    assert body["status"] == "pending"
    assert body["ticket_id"] is None and body["conversation_id"] is None
    assert body["query_type"] is None
    assert body["answered_by"]["id"] == str(user.id)
    assert body["question"] == WRITE["question"]


def test_handoff_answers_say_where_they_came_from(tenant_a, login_as):
    make_candidate(tenant_a)

    body = login_as(tenant_a.owner).get(URL).json()

    assert body["items"][0]["origin"] == "handoff"


@pytest.mark.parametrize("role", ["agent", "viewer"])
def test_other_roles_cannot_write_answers(tenant_a, login_as, role):
    user = tenant_a.agent if role == "agent" else tenant_a.users[role]

    assert login_as(user).post(URL, WRITE, format="json").status_code == 403


def test_a_written_answer_is_approved_into_knowledge(
    tenant_a, login_as, django_capture_on_commit_callbacks
):
    written = login_as(tenant_a.users["knowledge_editor"]).post(URL, WRITE, format="json").json()

    owner = login_as(tenant_a.owner)
    with django_capture_on_commit_callbacks(execute=True):
        approved = owner.post(f"{URL}/{written['id']}/approve")

    assert approved.status_code == 200, approved.content
    source = source_by_id(tenant_a, approved.json()["knowledge_source_id"])
    assert source.type == KnowledgeSource.Type.LEARNED_ANSWER


def test_the_same_question_cannot_wait_twice(tenant_a, login_as):
    client = login_as(tenant_a.owner)
    assert client.post(URL, WRITE, format="json").status_code == 201

    again = client.post(URL, {**WRITE, "question": "  do you ship to NEPAL? "}, format="json")

    assert again.status_code == 409
    assert len(candidates_of(tenant_a)) == 1


def test_written_answers_go_through_the_privacy_layers(tenant_a, login_as):
    body = (
        login_as(tenant_a.owner)
        .post(
            URL,
            {"question": "How do I reach support?", "answer": f"Call me on {PHONE}."},
            format="json",
        )
        .json()
    )

    assert PHONE not in body["answer"]
    # flagged like a handoff answer: it cannot be approved until it is edited out
    assert body["contains_personal_data"] is True


@pytest.mark.parametrize(
    "data",
    [
        {"question": "", "answer": "Yes"},
        {"question": "Is it free?", "answer": "  "},
        {"question": "x" * 1001, "answer": "Yes"},
        {"answer": "Yes"},
    ],
)
def test_written_answers_are_checked(tenant_a, login_as, data):
    assert login_as(tenant_a.owner).post(URL, data, format="json").status_code == 400


def test_writing_is_off_while_learned_answers_are_hidden(tenant_a, login_as, settings):
    settings.HIDDEN_FEATURES = ["learned_answers"]

    assert login_as(tenant_a.owner).post(URL, WRITE, format="json").status_code == 404


def test_a_written_answer_has_no_ticket_and_a_handoff_one_needs_one(tenant_a):
    with tenant_transaction(tenant_a.tenant.id):
        with pytest.raises(IntegrityError):
            KnowledgeCandidate.objects.create(
                tenant=tenant_a.tenant, origin="handoff", question="Q?", answer="A"
            )


def test_editing_the_question_keeps_it_grouped_with_unanswered_questions(tenant_a, login_as):
    candidate = make_candidate(tenant_a)
    client = login_as(tenant_a.owner)

    client.patch(f"{URL}/{candidate.id}", {"question": "Do  you SHIP to Nepal?"}, format="json")

    assert reload_candidate(candidate).question_key == "do you ship to nepal?"
