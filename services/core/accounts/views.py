"""Login and user management endpoints (B10), as in docs/openapi/core.yaml.

Public:     POST /v1/auth/register, /v1/auth/login, /v1/auth/refresh
Logged in:  POST /v1/auth/logout, GET /v1/auth/me
Owner/admin: /v1/users, /v1/users/{id}

Every view runs inside one database transaction (ATOMIC_REQUESTS); the tenant
for Row-Level Security comes from the access token (JWTAuthentication) or, for
login / register / refresh, is set here with tenant_context(...).
"""

import uuid

from django.contrib.auth.hashers import check_password, make_password
from django.db import IntegrityError, transaction
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.exceptions import AuthenticationFailed, NotFound, PermissionDenied
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.generics import GenericAPIView
from rest_framework.response import Response

from accounts.authentication import AUTHENTICATE_HEADER
from accounts.models import RefreshToken, User, UserDirectory, normalize_email
from accounts.permissions import ADMINS, ALL_ROLES, OWNER, HasRole
from accounts.serializers import (
    EMAIL_TAKEN,
    CreateUserSerializer,
    LoginResponseSerializer,
    LoginSerializer,
    MeSerializer,
    RefreshSerializer,
    RegisterResponseSerializer,
    RegisterSerializer,
    TokenPairSerializer,
    UpdateUserSerializer,
    UserFilterSerializer,
    UserSerializer,
)
from accounts.tokens import (
    REFRESH,
    RefreshTokenReused,
    TokenError,
    decode_token,
    is_allowed_to_log_in,
    issue_token_pair,
    revoke_all_for_user,
    revoke_family,
    rotate_refresh_token,
)
from audit.record import record, record_after
from platform_common.errors import Conflict, error_body
from platform_common.pagination import PagePagination
from platform_common.tenancy.context import tenant_context
from tenant_settings import services as tenant_settings
from tenants.models import Tenant

LOGIN_FAILED = "Invalid email or password."
INVALID_REFRESH = "Invalid or expired refresh token."

# Checked when the email is unknown, so a wrong email takes as long as a wrong
# password (nobody can find out which emails exist by timing the answer)
_DUMMY_PASSWORD_HASH = make_password("not-a-real-password")


def _mark_logged_in(user: User) -> None:
    user.last_login = timezone.now()
    user.save(update_fields=["last_login"])


def _login_failure_reason(user: User | None, password: str) -> str:
    """For the audit log only; the caller always gets the same LOGIN_FAILED message."""
    if user is None or not user.check_password(password):
        return "wrong_password"
    return "inactive"  # deactivated user or company


class PublicAuthView(GenericAPIView):
    """Endpoints that need no login (register, login, refresh)."""

    authentication_classes: list = []
    permission_classes: list = []

    def get_authenticate_header(self, request):
        return AUTHENTICATE_HEADER  # wrong password etc. -> 401, not 403


# ---------------------------------------------------------------------
# /v1/auth/...
# ---------------------------------------------------------------------
class RegisterView(PublicAuthView):
    serializer_class = RegisterSerializer

    @extend_schema(responses={201: RegisterResponseSerializer})
    def post(self, request):
        """Onboarding: create the client company and its owner, then log the owner in."""
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        tenant_id = uuid.uuid4()
        try:
            with tenant_context(tenant_id), transaction.atomic():
                tenant = Tenant.objects.create(id=tenant_id, name=data["company_name"])
                user = User.objects.create_user(
                    tenant=tenant,
                    email=data["email"],
                    name=data["name"],
                    role=OWNER,
                    password=data["password"],
                )
                tenant_settings.current(tenant)  # settings version 1 with defaults (B12)
                _mark_logged_in(user)
                pair = issue_token_pair(user)
                record(
                    request,
                    "auth.registered",
                    actor=("user", user.id),
                    target=("tenant", tenant.id),
                    tenant_id=tenant.id,
                )
        except IntegrityError as exc:  # the same email registered at the same moment
            raise DRFValidationError({"email": [EMAIL_TAKEN]}) from exc

        body = {
            "user": UserSerializer(user).data,
            "tenant": {"id": str(tenant.id), "name": tenant.name},
            "access": pair.access,
            "refresh": pair.refresh,
        }
        return Response(body, status=status.HTTP_201_CREATED)


class LoginView(PublicAuthView):
    serializer_class = LoginSerializer

    @extend_schema(responses={200: LoginResponseSerializer})
    def post(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = normalize_email(serializer.validated_data["email"])
        password = serializer.validated_data["password"]

        # 1. Which tenant? (the login directory has no RLS and no password)
        entry = UserDirectory.objects.filter(email=email).first()
        if entry is None:
            check_password(password, _DUMMY_PASSWORD_HASH)
            raise AuthenticationFailed(LOGIN_FAILED)

        # 2. Load the user as that tenant (RLS) and check the password
        with tenant_context(entry.tenant_id):
            user = User.objects.select_related("tenant").filter(id=entry.user_id).first()
            if user is None or not user.check_password(password) or not is_allowed_to_log_in(user):
                # Saved after the response: the 401 rolls this request back
                record_after(
                    request,
                    "auth.login_failed",
                    actor=("user", entry.user_id),
                    tenant_id=entry.tenant_id,
                    metadata={"reason": _login_failure_reason(user, password)},
                )
                raise AuthenticationFailed(LOGIN_FAILED)
            _mark_logged_in(user)
            pair = issue_token_pair(user)
            record(request, "auth.login", actor=("user", user.id), tenant_id=user.tenant_id)

        return Response(
            {"access": pair.access, "refresh": pair.refresh, "user": UserSerializer(user).data}
        )


class RefreshView(PublicAuthView):
    serializer_class = RefreshSerializer

    @extend_schema(responses={200: TokenPairSerializer})
    def post(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            claims = decode_token(serializer.validated_data["refresh"], REFRESH)
        except TokenError as exc:
            raise AuthenticationFailed(INVALID_REFRESH) from exc

        with tenant_context(claims["tenant_id"]):
            try:
                _, pair = rotate_refresh_token(claims)
            except RefreshTokenReused as reused:
                # Kept: _refresh_failed() answers 401 without rolling back
                record(
                    request,
                    "auth.refresh_reused",
                    actor=("user", reused.user_id),
                    tenant_id=claims["tenant_id"],
                )
                return _refresh_failed(request)
            except TokenError:
                return _refresh_failed(request)

        return Response(TokenPairSerializer(pair).data)


def _refresh_failed(request) -> Response:
    """401 as a normal response, NOT a raised exception.

    A raised exception would roll back the request's transaction (ATOMIC_REQUESTS)
    and undo what rotate_refresh_token() wrote - for a reused (stolen) token that
    is the revocation of its whole family, which must stay.
    """
    return Response(
        error_body("not_authenticated", INVALID_REFRESH, request=request),
        status=status.HTTP_401_UNAUTHORIZED,
        headers={"WWW-Authenticate": AUTHENTICATE_HEADER},
    )


class LogoutView(GenericAPIView):
    permission_classes = [HasRole.of(*ALL_ROLES)]
    serializer_class = RefreshSerializer

    @extend_schema(responses={204: None})
    def post(self, request):
        """Revoke this login's refresh token (and the rest of its family)."""
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            claims = decode_token(serializer.validated_data["refresh"], REFRESH)
        except TokenError as exc:
            raise DRFValidationError({"refresh": [INVALID_REFRESH]}) from exc
        if claims["sub"] != str(request.user.id):
            raise DRFValidationError({"refresh": ["This refresh token is not yours."]})

        row = RefreshToken.objects.filter(id=claims["jti"], user=request.user).first()
        if row is not None:
            revoke_family(row.family_id)
        record(request, "auth.logout")
        return Response(status=status.HTTP_204_NO_CONTENT)


class MeView(GenericAPIView):
    permission_classes = [HasRole.of(*ALL_ROLES)]
    serializer_class = MeSerializer

    def get(self, request):
        return Response(MeSerializer(request.user).data)


# ---------------------------------------------------------------------
# /v1/users (owner, admin)
# ---------------------------------------------------------------------
def _only_owners_manage_owners(request, target_role: str | None = None, target=None) -> None:
    """Admins manage everyone except owners; only an owner may touch an owner."""
    touches_owner = target_role == OWNER or (target is not None and target.role == OWNER)
    if touches_owner and request.user.role != OWNER:
        raise PermissionDenied("Only an owner can manage owners.")


def _keep_one_active_owner(target: User) -> None:
    """A company must always keep at least one active owner."""
    others = User.objects.filter(role=OWNER, is_active=True).exclude(id=target.id)
    if target.role == OWNER and target.is_active and not others.exists():
        raise Conflict("The company must keep at least one active owner.")


class UserListView(GenericAPIView):
    permission_classes = [HasRole.of(*ADMINS)]
    serializer_class = UserSerializer
    pagination_class = PagePagination

    @extend_schema(
        parameters=[
            OpenApiParameter("role", str, enum=list(ALL_ROLES)),
            OpenApiParameter("is_active", bool),
        ],
        responses={200: UserSerializer(many=True)},
    )
    def get(self, request):
        filters = UserFilterSerializer(data=request.query_params)
        filters.is_valid(raise_exception=True)
        # No tenant filter needed: Row-Level Security only returns this tenant's users
        users = User.objects.order_by("created_at", "id")
        if filters.validated_data.get("role"):
            users = users.filter(role=filters.validated_data["role"])
        if filters.validated_data.get("is_active") is not None:
            users = users.filter(is_active=filters.validated_data["is_active"])
        page = self.paginate_queryset(users)
        return self.get_paginated_response(UserSerializer(page, many=True).data)

    @extend_schema(request=CreateUserSerializer, responses={201: UserSerializer})
    def post(self, request):
        serializer = CreateUserSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        _only_owners_manage_owners(request, target_role=data["role"])
        try:
            with transaction.atomic():
                user = User.objects.create_user(
                    tenant=request.user.tenant,
                    email=data["email"],
                    name=data["name"],
                    role=data["role"],
                    password=data["password"],
                )
        except IntegrityError as exc:
            raise DRFValidationError({"email": [EMAIL_TAKEN]}) from exc
        record(request, "user.created", target=("user", user.id), metadata={"role": user.role})
        return Response(UserSerializer(user).data, status=status.HTTP_201_CREATED)


class UserDetailView(GenericAPIView):
    permission_classes = [HasRole.of(*ADMINS)]
    serializer_class = UserSerializer

    def _get_user(self, user_id) -> User:
        # Another tenant's user is invisible (RLS), so it is simply "not found"
        user = User.objects.select_for_update().filter(id=user_id).first()
        if user is None:
            raise NotFound("User not found.")
        return user

    def get(self, request, id):
        return Response(UserSerializer(self._get_user(id)).data)

    @extend_schema(request=UpdateUserSerializer, responses={200: UserSerializer})
    def patch(self, request, id):
        target = self._get_user(id)
        serializer = UpdateUserSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        new_role = data.get("role", target.role)
        _only_owners_manage_owners(request, target_role=new_role, target=target)
        if target.role == OWNER and new_role != OWNER:
            _keep_one_active_owner(target)

        old_role = target.role
        for field in ("name", "role"):
            if field in data:
                setattr(target, field, data[field])
        target.save(update_fields=["name", "role", "updated_at"])
        facts = {"fields": sorted(data)}
        if target.role != old_role:
            facts.update(old_role=old_role, new_role=target.role)
        record(request, "user.updated", target=("user", target.id), metadata=facts)
        return Response(UserSerializer(target).data)

    @extend_schema(responses={204: None})
    def delete(self, request, id):
        """Deactivate (the row stays for the audit log) and log the user out everywhere."""
        target = self._get_user(id)
        if target.id == request.user.id:
            raise Conflict("You cannot deactivate yourself.")
        _only_owners_manage_owners(request, target=target)
        _keep_one_active_owner(target)

        if target.is_active:
            target.is_active = False
            target.save(update_fields=["is_active", "updated_at"])
            revoke_all_for_user(target)
            record(request, "user.deactivated", target=("user", target.id))
        return Response(status=status.HTTP_204_NO_CONTENT)
