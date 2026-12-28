"""Creating knowledge candidates and turning approved ones into knowledge (B25).

offer_from_ticket()   called by POST /v1/tickets/{id}/resolve (tickets/views.py)
approve()             a learned_answer knowledge source, queued for the worker
"""

from __future__ import annotations

from django.utils import timezone

from knowledge import jobs, versions
from knowledge.models import KnowledgeSource
from knowledge_candidates import privacy
from knowledge_candidates.models import KnowledgeCandidate
from tickets.models import Ticket, TicketEvent

Status = KnowledgeCandidate.Status

# A source's name is at most 200 characters (KnowledgeSource.name)
_NAME_LENGTH = 200


def _agent_answer(ticket: Ticket) -> str:
    """The agent's replies on this ticket, in order (already privacy-protected, B22)."""
    replies = ticket.events.filter(type=TicketEvent.Type.REPLY_SENT).order_by("created_at", "id")
    messages = [(event.data or {}).get("message") for event in replies]
    return "\n\n".join(message.strip() for message in messages if message and message.strip())


def offer_from_ticket(ticket: Ticket, answered_by=None) -> KnowledgeCandidate | None:
    """Offer a resolved ticket's answer as knowledge.

    The caller has already checked offer_as_knowledge = true and case_specific = false.
    - No agent reply on the ticket: nothing to learn, no candidate.
    - The ticket already has a pending candidate (it was reopened and resolved again):
      that candidate gets the new texts.
    The ticket row is locked by the resolve view, so two resolves cannot race here.
    `answered_by` is the teammate who resolved it ("answered by" on Learned answers).
    """
    answer = _agent_answer(ticket)
    if not answer:
        return None
    # The visitor's own question (decision 0035); tickets from before only have the summary
    checked = privacy.check(ticket.question or ticket.summary or "", answer)

    candidate = ticket.knowledge_candidates.filter(status=Status.PENDING).first()
    if candidate is None:
        candidate = KnowledgeCandidate(
            tenant_id=ticket.tenant_id,
            ticket=ticket,
            conversation_id=ticket.conversation_id,
        )
    candidate.answered_by = answered_by
    candidate.question = checked.question
    candidate.answer = checked.answer
    candidate.contains_personal_data = checked.contains_personal_data
    candidate.personal_data_types = checked.personal_data_types
    candidate.save()
    return candidate


def pending_for(question: str) -> KnowledgeCandidate | None:
    """A pending answer to the same question (grouped like analytics), if there is one."""
    from usage.record import question_key

    return KnowledgeCandidate.objects.filter(
        status=KnowledgeCandidate.Status.PENDING, question_key=question_key(question)
    ).first()


def write(tenant_id, question: str, answer: str, user) -> KnowledgeCandidate:
    """A teammate's answer to an unanswered question (decision 0037): waits for review like
    a handoff answer, after the same privacy layers."""
    checked = privacy.check(question, answer)
    return KnowledgeCandidate.objects.create(
        tenant_id=tenant_id,
        origin=KnowledgeCandidate.Origin.WRITTEN,
        question=checked.question,
        answer=checked.answer,
        contains_personal_data=checked.contains_personal_data,
        personal_data_types=checked.personal_data_types,
        answered_by=user,
    )


def update_texts(candidate: KnowledgeCandidate, question: str, answer: str) -> None:
    """Save edited texts (after the privacy layers) and the result of the new scan."""
    checked = privacy.check(question, answer)
    candidate.question = checked.question
    candidate.answer = checked.answer
    candidate.contains_personal_data = checked.contains_personal_data
    candidate.personal_data_types = checked.personal_data_types
    candidate.save()


def approve(candidate: KnowledgeCandidate, user, note: str | None) -> KnowledgeSource:
    """Create the learned_answer source and queue it for the worker (after commit).

    It skips the source review (pending) on purpose: approving the candidate IS the
    review, as the contract says ("goes straight to approved and is ingested").
    created_by stays null: the system created it (contract: KnowledgeSource.created_by).
    """
    now = timezone.now()
    source = KnowledgeSource.objects.create(
        tenant_id=candidate.tenant_id,
        type=KnowledgeSource.Type.LEARNED_ANSWER,
        name=_source_name(candidate.question),
        content={"question": candidate.question, "answer": candidate.answer},
        status=KnowledgeSource.Status.APPROVED,
        approved_by=user,
        approved_at=now,
    )
    versions.record_added(source, versions.SYSTEM)
    versions.record_review(source, versions.actor_of(user), "approved")
    jobs.queue_ingestion(source)

    candidate.status = Status.APPROVED
    candidate.knowledge_source = source
    candidate.review_note = note
    candidate.reviewed_by = user
    candidate.reviewed_at = now
    candidate.save()
    return source


def reject(candidate: KnowledgeCandidate, user, note: str | None) -> None:
    candidate.status = Status.REJECTED
    candidate.review_note = note
    candidate.reviewed_by = user
    candidate.reviewed_at = timezone.now()
    candidate.save()


def _source_name(question: str) -> str:
    """The question on one line, cut to fit a source name."""
    name = " ".join(question.split())
    if len(name) <= _NAME_LENGTH:
        return name
    return name[: _NAME_LENGTH - 3].rstrip() + "..."
