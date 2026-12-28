"""Users and the login directory (B09).

User
    A dashboard user. Belongs to exactly one tenant. Tenant-owned table with
    Row-Level Security: queries only ever see the current tenant's users.

UserDirectory
    email -> (tenant_id, user_id). At login (B10) only the email is known, not
    the tenant, and RLS hides every user until the tenant is set. So login
    first looks up the tenant here, sets it, then loads the user under RLS.
    This is the ONE documented table without RLS: it holds no password and
    no personal data except the email (docs/decisions/0005-tenant-isolation-rls.md).
"""

import uuid
from datetime import timedelta

from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.db import models, transaction
from django.utils import timezone

from platform_common.tenancy.context import require_current_tenant


class UserManager(BaseUserManager):
    use_in_migrations = True

    def create_user(self, *, tenant, email, name, role, password=None, custom_role=None):
        """Create a user AND its login-directory entry, in one transaction.

        Must run as the user's tenant (RLS would refuse anything else anyway):
            with tenant_transaction(tenant.id):
                User.objects.create_user(tenant=tenant, email=..., name=..., role=...)
        """
        if require_current_tenant() != tenant.id:
            raise ValueError("create_user() must run as the user's own tenant.")
        email = normalize_email(email)
        if role not in User.Role.values:
            raise ValueError(f"Unknown role {role!r}.")

        with transaction.atomic(using=self._db):
            user = self.model(
                tenant=tenant, email=email, name=name, role=role, custom_role=custom_role
            )
            user.set_password(password)  # None -> a password that can never match
            user.save(using=self._db)
            UserDirectory.objects.using(self._db).create(
                email=email, tenant_id=tenant.id, user_id=user.id
            )
        return user


def normalize_email(email: str) -> str:
    """Emails are stored in lowercase, so login is not case-sensitive."""
    return email.strip().lower()


class User(AbstractBaseUser):
    """Dashboard user. Roles decide what each user may do (B10)."""

    class Role(models.TextChoices):
        OWNER = "owner", "Owner"
        ADMIN = "admin", "Admin"
        KNOWLEDGE_EDITOR = "knowledge_editor", "Knowledge editor"
        AGENT = "agent", "Agent"
        VIEWER = "viewer", "Viewer"
        # A role the owner created (decision 0033): see custom_role
        CUSTOM = "custom", "Custom role"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.PROTECT, related_name="users")
    email = models.EmailField(unique=True)  # unique across the platform, lowercase
    name = models.CharField(max_length=200)
    role = models.CharField(max_length=20, choices=Role.choices)
    # When role is "custom": the company's role with the permissions the owner ticked (0033)
    custom_role = models.ForeignKey(
        "roles.Role",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="users",
    )
    # Deactivated users keep their row (audit log); they can no longer log in
    is_active = models.BooleanField(default=True)
    # Set when an owner/admin chose the password (new teammate, reset): the person must
    # choose their own before doing anything else (decision 0029)
    must_change_password = models.BooleanField(default=False)
    # Handed-over chats (decision 0035): the "Available" switch, and the dashboard's last
    # check-in. Available + checked in within ONLINE_FOR = new chats can be routed here.
    available = models.BooleanField(default=False)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    # From AbstractBaseUser: password (hashed), last_login

    objects = UserManager()

    USERNAME_FIELD = "email"
    EMAIL_FIELD = "email"
    REQUIRED_FIELDS = ["name"]

    class Meta:
        db_table = "users"
        ordering = ["created_at", "id"]
        constraints = [
            # A custom role always names the company's role; the fixed roles never do (0033)
            models.CheckConstraint(
                condition=(
                    models.Q(role="custom", custom_role__isnull=False)
                    | (~models.Q(role="custom") & models.Q(custom_role__isnull=True))
                ),
                name="users_custom_role_matches",
            ),
        ]

    def __str__(self) -> str:
        return self.email

    @property
    def online(self) -> bool:
        """The dashboard checked in recently (decision 0035)."""
        return self.last_seen_at is not None and self.last_seen_at >= timezone.now() - ONLINE_FOR


# A specialist counts as online this long after the dashboard's last check-in (it checks in
# every 30 seconds while open), decision 0035
ONLINE_FOR = timedelta(minutes=2)


class RefreshToken(models.Model):
    """An issued refresh token (B10), so it can be revoked (logout, rotation, deactivation).

    The row's id is the token's "jti" claim. The token itself is never stored.
    Tenant-owned: RLS like every tenant table.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="+")
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="refresh_tokens")
    # All tokens of one login share a family; reuse of a revoked token revokes the family
    family_id = models.UUIDField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    replaced_by = models.UUIDField(null=True, blank=True)

    class Meta:
        db_table = "refresh_tokens"

    def __str__(self) -> str:
        return f"refresh token {self.id}"


class UserDirectory(models.Model):
    """Login lookup: email -> tenant and user. No RLS, no password (see module docstring)."""

    email = models.EmailField(primary_key=True)
    tenant_id = models.UUIDField()
    user_id = models.UUIDField(unique=True)

    class Meta:
        db_table = "user_directory"

    def __str__(self) -> str:
        return self.email
