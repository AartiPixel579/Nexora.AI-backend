"""Request and response shapes for login and users (B10), as in docs/openapi/core.yaml."""

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers

from accounts.models import User, UserDirectory, normalize_email

EMAIL_TAKEN = "This email is already registered."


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


class UserSerializer(serializers.ModelSerializer):
    last_login_at = serializers.DateTimeField(source="last_login", allow_null=True)

    class Meta:
        model = User
        fields = [
            "id",
            "email",
            "name",
            "role",
            "is_active",
            "must_change_password",
            "created_at",
            "last_login_at",
        ]
        read_only_fields = fields


class MeSerializer(serializers.ModelSerializer):
    tenant = TenantSummarySerializer()

    class Meta:
        model = User
        fields = ["id", "email", "name", "role", "must_change_password", "tenant"]
        read_only_fields = fields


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


class CreateUserSerializer(serializers.Serializer):
    email = serializers.EmailField()
    name = serializers.CharField(min_length=1, max_length=200)
    role = serializers.ChoiceField(choices=User.Role.choices)
    password = serializers.CharField(min_length=8, write_only=True, trim_whitespace=False)

    def validate_email(self, value):
        return check_new_email(value)

    def validate(self, attrs):
        check_password_strength(attrs["password"], email=attrs["email"], name=attrs["name"])
        return attrs


class UpdateUserSerializer(serializers.Serializer):
    name = serializers.CharField(min_length=1, max_length=200, required=False)
    role = serializers.ChoiceField(choices=User.Role.choices, required=False)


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
