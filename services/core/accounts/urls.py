"""Routes of the accounts app (B10). Paths as in docs/openapi/core.yaml (no trailing slash)."""

from django.urls import path

from accounts import views

urlpatterns = [
    path("auth/register", views.RegisterView.as_view(), name="auth-register"),
    path("auth/login", views.LoginView.as_view(), name="auth-login"),
    path("auth/refresh", views.RefreshView.as_view(), name="auth-refresh"),
    path("auth/logout", views.LogoutView.as_view(), name="auth-logout"),
    path("auth/me", views.MeView.as_view(), name="auth-me"),
    path("auth/me/availability", views.AvailabilityView.as_view(), name="auth-me-availability"),
    path("auth/me/heartbeat", views.HeartbeatView.as_view(), name="auth-me-heartbeat"),
    path("auth/change-password", views.ChangePasswordView.as_view(), name="auth-change-password"),
    path("auth/forgot-password", views.ForgotPasswordView.as_view(), name="auth-forgot-password"),
    path("auth/reset-password", views.ResetPasswordView.as_view(), name="auth-reset-password"),
    path("users", views.UserListView.as_view(), name="user-list"),
    path("users/<uuid:id>", views.UserDetailView.as_view(), name="user-detail"),
    path(
        "users/<uuid:id>/reset-password",
        views.ResetUserPasswordView.as_view(),
        name="user-reset-password",
    ),
    path("users/<uuid:id>/reactivate", views.ReactivateUserView.as_view(), name="user-reactivate"),
]
