"""Knowledge candidate endpoints (B25), as in docs/openapi/core.yaml.

Roles: owner, admin, knowledge_editor list, read and edit; only owner and admin approve
and reject (0013 update, from the BRD roles table).

    GET   /v1/knowledge-candidates            ?status=pending|approved|rejected, paged
    POST  /v1/knowledge-candidates            write an answer to an unanswered question (0037)
    GET   /v1/knowledge-candidates/{id}
    PATCH /v1/knowledge-candidates/{id}       edit question / answer (pending only)
    POST  /v1/knowledge-candidates/{id}/approve
    POST  /v1/knowledge-candidates/{id}/reject

Candidates come from POST /v1/tickets/{id}/resolve (origin handoff) or from a teammate
writing an answer to an unanswered question (origin written, decision 0037).
Every view runs in one database transaction (ATOMIC_REQUESTS) as the user's tenant
(Row-Level Security), so another tenant's candidate is simply "not found". Actions lock
the candidate row, so two reviewers acting at the same moment are handled one by one.
"""

from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.exceptions import NotFound
from rest_framework.generics import GenericAPIView
from rest_framework.response import Response

from accounts.models import User
from accounts.permissions import HasPermission
from audit.record import record
from config.features import FeatureShown
from knowledge_candidates import privacy, services
from knowledge_candidates.models import KnowledgeCandidate
from knowledge_candidates.serializers import (
    CandidateFilterSerializer,
    KnowledgeCandidateSerializer,
    ReviewNoteSerializer,
    UpdateCandidateSerializer,
    WriteAnswerSerializer,
)
from platform_common.errors import Conflict, PersonalDataDetected
from platform_common.pagination import PagePagination

Status = KnowledgeCandidate.Status

REVIEWERS = (User.Role.OWNER, User.Role.ADMIN, User.Role.KNOWLEDGE_EDITOR)
# Approve / reject: knowledge editors draft, an owner or admin decides (BRD roles table)
APPROVERS = (User.Role.OWNER, User.Role.ADMIN)

NOT_PENDING = "Only candidates waiting for review (pending) can be changed."


def _get_candidate(candidate_id, *, for_update: bool = False) -> KnowledgeCandidate:
    candidates = KnowledgeCandidate.objects.select_related(
        "reviewed_by", "answered_by", "ticket__query_type"
    )
    if for_update:
        candidates = candidates.select_for_update(of=("self",))
    candidate = candidates.filter(id=candidate_id).first()
    if candidate is None:
        raise NotFound("Knowledge candidate not found.")
    return candidate


def _get_pending(candidate_id) -> KnowledgeCandidate:
    candidate = _get_candidate(candidate_id, for_update=True)
    if candidate.status != Status.PENDING:
        raise Conflict(NOT_PENDING)
    return candidate


def _ok(candidate: KnowledgeCandidate) -> Response:
    return Response(KnowledgeCandidateSerializer(candidate).data)


def _note(request) -> str | None:
    serializer = ReviewNoteSerializer(data=request.data or {})
    serializer.is_valid(raise_exception=True)
    return privacy.safe_note(serializer.validated_data.get("note"))


class CandidateListView(GenericAPIView):
    permission_classes = [
        FeatureShown.of("learned_answers"),
        HasPermission.of("learned_answers.review"),
    ]
    serializer_class = KnowledgeCandidateSerializer
    pagination_class = PagePagination

    @extend_schema(
        operation_id="knowledge_candidates_list",
        parameters=[OpenApiParameter("status", str, enum=Status.values)],
        responses={200: KnowledgeCandidateSerializer(many=True)},
    )
    def get(self, request):
        filters = CandidateFilterSerializer(data=request.query_params)
        filters.is_valid(raise_exception=True)
        # No tenant filter needed: Row-Level Security only returns this tenant's rows
        candidates = KnowledgeCandidate.objects.select_related(
            "reviewed_by", "answered_by", "ticket__query_type"
        )
        if "status" in filters.validated_data:
            candidates = candidates.filter(status=filters.validated_data["status"])
        page = self.paginate_queryset(candidates.order_by("-created_at", "-id"))
        return self.get_paginated_response(KnowledgeCandidateSerializer(page, many=True).data)

    @extend_schema(
        operation_id="knowledge_candidates_write",
        request=WriteAnswerSerializer,
        responses={201: KnowledgeCandidateSerializer},
    )
    def post(self, request):
        """Write an answer to an unanswered question (decision 0037). It waits for review."""
        serializer = WriteAnswerSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if services.pending_for(data["question"]) is not None:
            raise Conflict(
                "An answer to this question is already waiting for review. Edit that one instead."
            )
        candidate = services.write(
            request.user.tenant_id, data["question"], data["answer"], request.user
        )
        record(
            request,
            "knowledge_candidate.written",
            target=("knowledge_candidate", candidate.id),
            metadata={"contains_personal_data": candidate.contains_personal_data},
        )
        return Response(KnowledgeCandidateSerializer(candidate).data, status=201)


class CandidateDetailView(GenericAPIView):
    permission_classes = [
        FeatureShown.of("learned_answers"),
        HasPermission.of("learned_answers.review"),
    ]
    serializer_class = KnowledgeCandidateSerializer

    @extend_schema(operation_id="knowledge_candidates_get")
    def get(self, request, id):
        return _ok(_get_candidate(id))

    @extend_schema(
        operation_id="knowledge_candidates_update",
        request=UpdateCandidateSerializer,
        responses={200: KnowledgeCandidateSerializer},
    )
    def patch(self, request, id):
        serializer = UpdateCandidateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        candidate = _get_pending(id)
        services.update_texts(
            candidate,
            question=data.get("question", candidate.question),
            answer=data.get("answer", candidate.answer),
        )
        record(
            request,
            "knowledge_candidate.updated",
            target=("knowledge_candidate", candidate.id),
            metadata={"fields": sorted(data)},
        )
        return _ok(candidate)


class ApproveView(GenericAPIView):
    permission_classes = [
        FeatureShown.of("learned_answers"),
        HasPermission.of("learned_answers.approve"),
    ]
    serializer_class = ReviewNoteSerializer

    @extend_schema(
        operation_id="knowledge_candidates_approve",
        responses={200: KnowledgeCandidateSerializer},
    )
    def post(self, request, id):
        note = _note(request)
        candidate = _get_pending(id)
        if not candidate.question.strip():
            raise Conflict("Add the question first (edit the candidate), then approve it.")

        # Scan again (not only the saved flag): the privacy rules may have improved
        # since the candidate was saved
        checked = privacy.check(candidate.question, candidate.answer)
        if checked.contains_personal_data:
            raise PersonalDataDetected(
                "This answer still contains personal data. Edit it out, then approve.",
                details={"personal_data_types": checked.personal_data_types},
            )

        source = services.approve(candidate, request.user, note)
        record(
            request,
            "knowledge_candidate.approved",
            target=("knowledge_candidate", candidate.id),
            metadata={"knowledge_source_id": str(source.id)},
        )
        return _ok(candidate)


class RejectView(GenericAPIView):
    permission_classes = [
        FeatureShown.of("learned_answers"),
        HasPermission.of("learned_answers.approve"),
    ]
    serializer_class = ReviewNoteSerializer

    @extend_schema(
        operation_id="knowledge_candidates_reject",
        responses={200: KnowledgeCandidateSerializer},
    )
    def post(self, request, id):
        note = _note(request)
        candidate = _get_pending(id)
        services.reject(candidate, request.user, note)
        record(
            request, "knowledge_candidate.rejected", target=("knowledge_candidate", candidate.id)
        )
        return _ok(candidate)
