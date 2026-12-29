"""Login and user management endpoints (B10), as in docs/openapi/core.yaml.

Public:     POST /v1/auth/register, /v1/auth/login, /v1/auth/refresh,
            /v1/auth/forgot-password, /v1/auth/reset-password (decision 0029)
Logged in:  POST /v1/auth/logout, GET/PATCH /v1/auth/me, POST /v1/auth/change-password
Owner/admin: /v1/users, /v1/users/{id}, /v1/users/{id}/reset-password, .../reactivate

Every view runs inside one database transaction (ATOMIC_REQUESTS); the tenant
for Row-Level Security comes from the access token (JWTAuthentication) or, for
login / register / refresh, is set here with tenant_context(...).
"""

import uuid

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.tokens import default_token_generator
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from query_types import services as query_types
from rest_framework import status
from rest_framework.exceptions import AuthenticationFailed, NotFound, PermissionDenied, Throttled
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.generics import GenericAPIView
from rest_framework.response import Response

from accounts import emails
from accounts.authentication import AUTHENTICATE_HEADER
from accounts.models import RefreshToken, User, UserDirectory, normalize_email
from accounts.permissions import ALL_ROLES, OWNER, HasPermission, HasRole
from accounts.serializers import (
    COMPANY_TAKEN,
    EMAIL_TAKEN,
    AvailabilitySerializer,
    ChangePasswordSerializer,
    CreateUserSerializer,
    ForgotPasswordSerializer,
    LoginResponseSerializer,
    LoginSerializer,
    MeSerializer,
    RefreshSerializer,
    RegisterResponseSerializer,
    RegisterSerializer,
    ResetPasswordSerializer,
    SetPasswordSerializer,
    TokenPairSerializer,
    UpdateMeSerializer,
    UpdateUserSerializer,
    UserFilterSerializer,
    UserSerializer,
    check_password_for,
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
from audit.record import client_ip, record, record_after
from platform_common.errors import Conflict, error_body
from platform_common.pagination import PagePagination
from platform_common.tenancy.context import tenant_context
from tenant_settings import services as tenant_settings
from tenants.models import CompanyDirectory, Tenant, company_key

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
                # Taken at the same moment by another sign-up: IntegrityError below (0040)
                CompanyDirectory.objects.create(key=company_key(tenant.name), tenant_id=tenant.id)
                user = User.objects.create_user(
                    tenant=tenant,
                    email=data["email"],
                    name=data["name"],
                    role=OWNER,
                    password=data["password"],
                )
                tenant_settings.current(tenant)  # settings version 1 with defaults (B12)
                query_types.general()  # the "General" query type (decision 0035)
                _mark_logged_in(user)
                pair = issue_token_pair(user)
                record(
                    request,
                    "auth.registered",
                    actor=("user", user.id),
                    target=("tenant", tenant.id),
                    tenant_id=tenant.id,
                )
        except IntegrityError as exc:  # the same email or company at the same moment
            if CompanyDirectory.objects.filter(key=company_key(data["company_name"])).exists():
                raise DRFValidationError({"company_name": [COMPANY_TAKEN]}) from exc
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
    allowed_before_password_change = True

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
    allowed_before_password_change = True  # the dashboard needs to know who is logged in

    def get(self, request):
        return Response(MeSerializer(request.user).data)

    @extend_schema(request=UpdateMeSerializer, responses={200: MeSerializer})
    def patch(self, request):
        """Profile: change your own name (decision 0029)."""
        if request.user.must_change_password:
            from accounts.permissions import PASSWORD_CHANGE_REQUIRED

            raise PermissionDenied(PASSWORD_CHANGE_REQUIRED)
        serializer = UpdateMeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = request.user
        user.name = serializer.validated_data["name"]
        user.save(update_fields=["name", "updated_at"])
        record(request, "user.updated", target=("user", user.id), metadata={"fields": ["name"]})
        return Response(MeSerializer(user).data)


SPECIALISTS = (OWNER, User.Role.AGENT)  # who can answer handed-over chats (decision 0035)


class AvailabilityView(GenericAPIView):
    """The "Available" switch for handed-over chats (decision 0035)."""

    permission_classes = [HasPermission.of("handoff.specialist")]
    serializer_class = AvailabilitySerializer

    @extend_schema(operation_id="auth_me_availability", responses={200: MeSerializer})
    def put(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = request.user
        available = serializer.validated_data["available"]
        if user.available != available:
            user.available = available
            user.last_seen_at = timezone.now()  # switching on counts as a check-in
            user.save(update_fields=["available", "last_seen_at", "updated_at"])
            record(
                request,
                "user.availability_changed",
                target=("user", user.id),
                metadata={"available": available},
            )
        return Response(MeSerializer(user).data)


class HeartbeatView(GenericAPIView):
    """The dashboard is open: check in every 30 seconds (decision 0035). No audit entry."""

    permission_classes = [HasPermission.of("handoff.specialist")]

    @extend_schema(operation_id="auth_me_heartbeat", request=None, responses={204: None})
    def post(self, request):
        User.objects.filter(id=request.user.id).update(last_seen_at=timezone.now())
        return Response(status=status.HTTP_204_NO_CONTENT)


class ChangePasswordView(GenericAPIView):
    """Choose a new password (also the forced change after an owner/admin set one).

    Every other login of this user is logged out; this one gets new tokens so the person
    can carry on (decision 0029)."""

    permission_classes = [HasRole.of(*ALL_ROLES)]
    serializer_class = ChangePasswordSerializer
    allowed_before_password_change = True

    @extend_schema(responses={200: LoginResponseSerializer})
    def post(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        user = request.user
        if not user.check_password(data["current_password"]):
            raise DRFValidationError({"current_password": ["The current password is wrong."]})
        if data["new_password"] == data["current_password"]:
            raise DRFValidationError(
                {"new_password": ["Choose a password different from the current one."]}
            )
        check_password_for(user, data["new_password"])
        user.set_password(data["new_password"])
        user.must_change_password = False
        user.save(update_fields=["password", "must_change_password", "updated_at"])
        revoke_all_for_user(user)
        pair = issue_token_pair(user)
        record(request, "auth.password_changed", target=("user", user.id))
        return Response(
            {"access": pair.access, "refresh": pair.refresh, "user": UserSerializer(user).data}
        )


# ---------------------------------------------------------------------
# Forgot password (public, decision 0029)
# ---------------------------------------------------------------------
FORGOT_ANSWER = "If this email has an active account, we sent a link to reset the password."
INVALID_RESET_LINK = "This link is invalid or has expired. Ask for a new one."


def _over_limit(key: str, limit: int) -> bool:
    """Count one more attempt in the last hour; True when over the limit."""
    cache.add(key, 0, timeout=60 * 60)
    try:
        count = cache.incr(key)
    except ValueError:  # expired between add and incr
        cache.set(key, 1, timeout=60 * 60)
        count = 1
    return count > limit


class ForgotPasswordView(PublicAuthView):
    serializer_class = ForgotPasswordSerializer

    @extend_schema(responses={202: None})
    def post(self, request):
        """Email a one-time reset link (1 hour). The answer is always the same, so nobody can
        find out which emails have an account."""
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = normalize_email(serializer.validated_data["email"])

        ip = client_ip(request) or "unknown"
        if _over_limit(f"forgot-password:ip:{ip}", settings.FORGOT_PASSWORD_PER_IP_PER_HOUR):
            raise Throttled(detail="Too many requests. Try again later.")
        if _over_limit(
            f"forgot-password:email:{email}", settings.FORGOT_PASSWORD_PER_EMAIL_PER_HOUR
        ):
            return _forgot_answer()  # same answer; no more emails to this address for now

        entry = UserDirectory.objects.filter(email=email).first()
        if entry is not None:
            with tenant_context(entry.tenant_id):
                user = User.objects.select_related("tenant").filter(id=entry.user_id).first()
                if user is not None and is_allowed_to_log_in(user):
                    token = default_token_generator.make_token(user)
                    link = f"{settings.DASHBOARD_URL}/reset-password?uid={user.id}&token={token}"
                    emails.send_password_reset(user.email, user.name, link)
                    record(
                        request,
                        "auth.password_reset_requested",
                        actor=("user", user.id),
                        tenant_id=user.tenant_id,
                    )
        return _forgot_answer()


def _forgot_answer() -> Response:
    return Response({"detail": FORGOT_ANSWER}, status=status.HTTP_202_ACCEPTED)


class ResetPasswordView(PublicAuthView):
    serializer_class = ResetPasswordSerializer

    @extend_schema(responses={204: None})
    def post(self, request):
        """Choose a new password with the link from the email; logs out everywhere."""
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        invalid = DRFValidationError({"token": [INVALID_RESET_LINK]})
        try:
            user_id = uuid.UUID(data["uid"])
        except ValueError:
            raise invalid from None

        entry = UserDirectory.objects.filter(user_id=user_id).first()
        if entry is None:
            raise invalid
        with tenant_context(entry.tenant_id):
            user = User.objects.select_related("tenant").filter(id=user_id).first()
            if (
                user is None
                or not is_allowed_to_log_in(user)
                or not default_token_generator.check_token(user, data["token"])
            ):
                raise invalid
            check_password_for(user, data["new_password"])
            user.set_password(data["new_password"])
            user.must_change_password = False
            user.save(update_fields=["password", "must_change_password", "updated_at"])
            revoke_all_for_user(user)
            record(
                request,
                "auth.password_reset",
                actor=("user", user.id),
                tenant_id=user.tenant_id,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------------
# /v1/users (owner, admin)
# ---------------------------------------------------------------------
def _only_owners_manage_owners(request, target_role: str | None = None, target=None) -> None:
    """Admins manage everyone except owners; only an owner may touch an owner."""
    touches_owner = target_role == OWNER or (target is not None and target.role == OWNER)
    if touches_owner and request.user.role != OWNER:
        raise PermissionDenied("Only an owner can manage owners.")


def _given_role(request, data, current=None) -> tuple[str, object]:
    """(role, custom_role) from a request: a fixed role, or role_id = a role the owner created
    (decision 0033). Nobody but an owner can give rights they do not have themselves."""
    from roles import services as access
    from roles.models import Role

    if "role_id" in data:
        custom = Role.objects.filter(id=data["role_id"], builtin__isnull=True).first()
        if custom is None:
            raise DRFValidationError({"role_id": ["This role does not exist."]})
        if request.user.role != OWNER and not set(custom.permissions) <= access.permissions_of(
            request.user
        ):
            raise PermissionDenied("You can only give a role with rights you have yourself.")
        return User.Role.CUSTOM, custom
    if "role" in data:
        return data["role"], None
    return current.role, current.custom_role


def _role_name(role: str, custom) -> str:
    return custom.name if custom is not None else role


def _keep_one_active_owner(target: User) -> None:
    """A company must always keep at least one active owner."""
    others = User.objects.filter(role=OWNER, is_active=True).exclude(id=target.id)
    if target.role == OWNER and target.is_active and not others.exists():
        raise Conflict("The company must keep at least one active owner.")


class UserListView(GenericAPIView):
    permission_classes = [HasPermission.of("team.manage")]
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
        role, custom = _given_role(request, data)
        _only_owners_manage_owners(request, target_role=role)
        try:
            with transaction.atomic():
                user = User.objects.create_user(
                    tenant=request.user.tenant,
                    email=data["email"],
                    name=data["name"],
                    role=role,
                    password=data["password"],
                    custom_role=custom,
                )
                # The owner/admin chose this password: the person must choose their own
                user.must_change_password = True
                user.save(update_fields=["must_change_password"])
        except IntegrityError as exc:
            raise DRFValidationError({"email": [EMAIL_TAKEN]}) from exc
        record(
            request,
            "user.created",
            target=("user", user.id),
            metadata={"role": _role_name(role, custom)},
        )
        return Response(UserSerializer(user).data, status=status.HTTP_201_CREATED)


class UserDetailView(GenericAPIView):
    permission_classes = [HasPermission.of("team.manage")]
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

        new_role, new_custom = _given_role(request, data, current=target)
        _only_owners_manage_owners(request, target_role=new_role, target=target)
        if target.role == OWNER and new_role != OWNER:
            _keep_one_active_owner(target)

        old_name = _role_name(target.role, target.custom_role)
        if "name" in data:
            target.name = data["name"]
        target.role, target.custom_role = new_role, new_custom
        target.save(update_fields=["name", "role", "custom_role", "updated_at"])
        facts = {"fields": sorted(data)}
        new_name = _role_name(target.role, target.custom_role)
        if new_name != old_name:
            facts.update(old_role=old_name, new_role=new_name)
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


class ResetUserPasswordView(GenericAPIView):
    """An owner/admin sets a temporary password for a teammate (decision 0029): the person is
    logged out everywhere and must choose their own password at the next login."""

    permission_classes = [HasPermission.of("team.manage")]
    serializer_class = SetPasswordSerializer

    @extend_schema(responses={204: None})
    def post(self, request, id):
        target = User.objects.select_for_update().filter(id=id).first()
        if target is None:
            raise NotFound("User not found.")
        if target.id == request.user.id:
            raise Conflict("Change your own password in your profile.")
        _only_owners_manage_owners(request, target=target)
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        check_password_for(target, serializer.validated_data["password"], field="password")
        target.set_password(serializer.validated_data["password"])
        target.must_change_password = True
        target.save(update_fields=["password", "must_change_password", "updated_at"])
        revoke_all_for_user(target)
        record(request, "user.password_reset", target=("user", target.id))
        return Response(status=status.HTTP_204_NO_CONTENT)


class ReactivateUserView(GenericAPIView):
    """Give a deactivated teammate access again, with the role they had (decision 0029)."""

    permission_classes = [HasPermission.of("team.manage")]
    serializer_class = UserSerializer

    @extend_schema(request=None, responses={200: UserSerializer})
    def post(self, request, id):
        target = User.objects.select_for_update().filter(id=id).first()
        if target is None:
            raise NotFound("User not found.")
        _only_owners_manage_owners(request, target=target)
        if not target.is_active:
            target.is_active = True
            target.save(update_fields=["is_active", "updated_at"])
            record(request, "user.reactivated", target=("user", target.id))
        return Response(UserSerializer(target).data)
