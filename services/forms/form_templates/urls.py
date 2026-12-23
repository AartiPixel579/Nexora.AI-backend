"""Form template routes (B26), as in docs/openapi/forms.yaml."""

from django.urls import path

from form_templates import views

urlpatterns = [
    path("v1/forms/templates", views.TemplateListView.as_view()),
    path("v1/forms/templates/upload-url", views.TemplateUploadUrlView.as_view()),
    path("v1/forms/templates/<uuid:id>", views.TemplateDetailView.as_view()),
    path("v1/forms/templates/<uuid:id>/document", views.TemplateDocumentView.as_view()),
    path("v1/forms/templates/<uuid:id>/restore", views.TemplateRestoreView.as_view()),
]
