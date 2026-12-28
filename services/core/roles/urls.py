"""Routes of the roles app (decision 0033)."""

from django.urls import path

from roles import views

urlpatterns = [
    path("permissions", views.PermissionListView.as_view(), name="permission-list"),
    path("roles", views.RoleListView.as_view(), name="role-list"),
    path("roles/<str:key>", views.RoleDetailView.as_view(), name="role-detail"),
]
