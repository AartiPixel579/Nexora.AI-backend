"""Request and response shapes for login and users (B10), as in docs/openapi/core.yaml."""

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers

from accounts.models import User, UserDirectory, normalize_email
from config import features
from tenants.models import CompanyDirectory, company_key

EMAIL_TAKEN = "This email is already registered."
COMPANY_TAKEN = (
    "A company with this name is already registered. If it is yours, ask its owner to add you "
    "as a teammate."
)
COMPANY_NO_LETTERS = "Enter a company name with letters or numbers."


def check_new_email(value: str) -> str:
    email = normalize_email(value)
    if UserDirectory.objects.filter(email=email).exists():
        raise serializers.ValidationError(EMAIL_TAKEN)
    return email


def check_password_strength(password: str, *, email: str, name: str) -> None:
    """Django's password rules (settings.AUTH_PASSWORD_VALIDATORS)."""
    try:
        validate_password(password, user=User(email=email, name=name))
    except DjangoValidationError as exc:
        raise serializers.ValidationError({"password": list(exc.messages)}) from exc


# ---------------------------------------------------------------------
# Responses
# ---------------------------------------------------------------------
class TenantSummarySerializer(serializers.Serializer):
    id = serializers.UUIDField()
    name = serializers.CharField()


class RoleRefSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    name = serializers.CharField()


class UserSerializer(serializers.ModelSerializer):
    last_login_at = serializers.DateTimeField(source="last_login", allow_null=True)
    # When role is "custom": the company's role (decision 0033)
    custom_role = RoleRefSerializer(allow_null=True, read_only=True)
    # Handed-over chats (decision 0035): the switch, and the dashboard checked in recently
    online = serializers.BooleanField(read_only=True)

    class Meta:
        model = User
        fields = [
            "id",
            "email",
            "name",
            "role",
            "custom_role",
            "is_active",
            "must_change_password",
            "created_at",
            "last_login_at",
            "available",
            "online",
        ]
        read_only_fields = fields


class MeSerializer(serializers.ModelSerializer):
    tenant = TenantSummarySerializer()
    # Unfinished features the dashboard hides (decision 0031)
    hidden_features = serializers.SerializerMethodField()
    # What this person may do (decision 0033): the dashboard shows pages and buttons by it
    custom_role = RoleRefSerializer(allow_null=True, read_only=True)
    permissions = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = [
            "id",
            "email",
            "name",
            "role",
            "custom_role",
            "permissions",
            "must_change_password",
            "tenant",
            "hidden_features",
            "available",
        ]
        read_only_fields = fields

    def get_hidden_features(self, user) -> list[str]:
        return features.hidden_features()

    def get_permissions(self, user) -> list[str]:
        from roles import services as access

        return sorted(access.permissions_of(user))


class TokenPairSerializer(serializers.Serializer):
    access = serializers.CharField()
    refresh = serializers.CharField()


class LoginResponseSerializer(TokenPairSerializer):
    user = UserSerializer()


class RegisterResponseSerializer(LoginResponseSerializer):
    tenant = TenantSummarySerializer()


# ---------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------
class RegisterSerializer(serializers.Serializer):
    company_name = serializers.CharField(min_length=1, max_length=200)
    name = serializers.CharField(min_length=1, max_length=200)
    email = serializers.EmailField()
    password = serializers.CharField(min_length=8, write_only=True, trim_whitespace=False)

    def validate_company_name(self, value):
        """The same company cannot register twice (decision 0040)."""
        key = company_key(value)
        if not key:
            raise serializers.ValidationError(COMPANY_NO_LETTERS)
        if CompanyDirectory.objects.filter(key=key).exists():
            raise serializers.ValidationError(COMPANY_TAKEN)
        return value.strip()

    def validate_email(self, value):
        return check_new_email(value)

    def validate(self, attrs):
        check_password_strength(attrs["password"], email=attrs["email"], name=attrs["name"])
        return attrs


class LoginSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True, trim_whitespace=False)


class RefreshSerializer(serializers.Serializer):
    refresh = serializers.CharField()


class GivenRoleField(serializers.ChoiceField):
    """A fixed role given to a teammate: not one that is hidden (decision 0031). A role the
    owner created is given with role_id instead (decision 0033)."""

    def __init__(self, **kwargs):
        choices = [c for c in User.Role.choices if c[0] != User.Role.CUSTOM]
        super().__init__(choices=choices, **kwargs)

    def to_internal_value(self, data):
        role = super().to_internal_value(data)
        if not features.role_available(role):
            raise serializers.ValidationError(features.ROLE_NOT_AVAILABLE)
        return role


def _one_role(attrs, required: bool):
    """Either a fixed role or role_id (a role the owner created), not both (decision 0033)."""
    if "role" in attrs and "role_id" in attrs:
        raise serializers.ValidationError({"role_id": ["Send either role or role_id."]})
    if required and "role" not in attrs and "role_id" not in attrs:
        raise serializers.ValidationError({"role": ["This field is required."]})


class CreateUserSerializer(serializers.Serializer):
    email = serializers.EmailField()
    name = serializers.CharField(min_length=1, max_length=200)
    role = GivenRoleField(required=False)
    role_id = serializers.UUIDField(required=False)
    password = serializers.CharField(min_length=8, write_only=True, trim_whitespace=False)

    def validate_email(self, value):
        return check_new_email(value)

    def validate(self, attrs):
        _one_role(attrs, required=True)
        check_password_strength(attrs["password"], email=attrs["email"], name=attrs["name"])
        return attrs


class UpdateUserSerializer(serializers.Serializer):
    name = serializers.CharField(min_length=1, max_length=200, required=False)
    role = GivenRoleField(required=False)
    role_id = serializers.UUIDField(required=False)

    def validate(self, attrs):
        _one_role(attrs, required=False)
        return attrs


class UserFilterSerializer(serializers.Serializer):
    role = serializers.ChoiceField(choices=User.Role.choices, required=False)
    is_active = serializers.BooleanField(required=False, allow_null=True, default=None)


# ---------------------------------------------------------------------
# Passwords and profile (decision 0029)
# ---------------------------------------------------------------------
class NewPasswordField(serializers.CharField):
    def __init__(self, **kwargs):
        super().__init__(min_length=8, max_length=128, write_only=True, trim_whitespace=False)


class ChangePasswordSerializer(serializers.Serializer):
    current_password = serializers.CharField(write_only=True, trim_whitespace=False)
    new_password = NewPasswordField()


class UpdateMeSerializer(serializers.Serializer):
    name = serializers.CharField(min_length=1, max_length=200)


class AvailabilitySerializer(serializers.Serializer):
    available = serializers.BooleanField()

    def to_internal_value(self, data):
        # Only JSON true / false (DRF would also take "yes" or 1)
        value = data.get("available") if isinstance(data, dict) else None
        if value is not True and value is not False:
            raise serializers.ValidationError({"available": ["Must be true or false."]})
        return {"available": value}


class SetPasswordSerializer(serializers.Serializer):
    """An owner/admin sets a temporary password for a teammate."""

    password = NewPasswordField()


class ForgotPasswordSerializer(serializers.Serializer):
    email = serializers.EmailField()


class ResetPasswordSerializer(serializers.Serializer):
    uid = serializers.CharField(max_length=100)
    token = serializers.CharField(max_length=200)
    new_password = NewPasswordField()


def check_password_for(user, password: str, field: str = "new_password") -> None:
    """Django's password rules for this user (similar to their email or name -> refused)."""
    try:
        validate_password(password, user=user)
    except DjangoValidationError as exc:
        raise serializers.ValidationError({field: list(exc.messages)}) from exc
