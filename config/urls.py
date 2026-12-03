"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path, reverse_lazy

from accounts.forms import EmailAuthenticationForm, StaffPasswordSetupForm
from accounts.views import (
    dashboard,
    enquiry_reply_generator,
    package_showcase,
    party_guide_hub,
    southland_addon_image,
    southland_party_guide,
    southland_question_resolve,
    southland_theme_list,
    southland_showcase_manage,
    southland_showcase_update,
    southland_theme_photo,
    team_accounts,
    theme_library,
    theme_library_direct_photo,
    theme_library_direct_photo_remove,
    theme_library_direct_photo_update,
    theme_library_location,
    theme_library_photo_create,
    theme_library_photo_remove,
    theme_library_summary_photo_update,
)
from config.views import health_check, initial_admin_password, party_planner_demo
from enquiries.views import add_enquiry_images, add_note, archive_enquiry, delete_note, enquiry_detail, enquiry_image, enquiry_list, extension_token_settings, new_store_enquiry, quick_update_status, reschedule_follow_up, update_enquiry, zumo_duplicate_check, zumo_ignore, zumo_import, zumo_imports, zumo_review_again, zumo_review_status

urlpatterns = [
    path("health/", health_check, name="health_check"),
    path("party-guide/southland/", southland_party_guide, name="southland_party_guide"),
    path("party-guide/southland/themes/", southland_theme_list, name="southland_theme_list"),
    path("party-guide/southland/<uuid:token>/", southland_party_guide, name="southland_party_guide_invite"),
    path(
        "party-guide/fountaingate/",
        southland_party_guide,
        {"venue_code": "fountaingate"},
        name="fountaingate_party_guide",
    ),
    path(
        "party-guide/fountaingate/<uuid:token>/",
        southland_party_guide,
        {"venue_code": "fountaingate"},
        name="fountaingate_party_guide_invite",
    ),
    path("party-guide/southland/theme-photo/<int:photo_id>/", southland_theme_photo, name="southland_theme_photo"),
    path("party-guide/southland/addon-image/<int:addon_id>/", southland_addon_image, name="southland_addon_image"),
    path("southland-showcase/manage/", southland_showcase_manage, name="southland_showcase_manage"),
    path(
        "southland-showcase/questions/<int:invite_id>/resolve/",
        southland_question_resolve,
        name="southland_question_resolve",
    ),
    path("southland-showcase/manage/update/", southland_showcase_update, name="southland_showcase_update"),
    path("party-planner/demo/", party_planner_demo, name="party_planner_demo"),
    path(
        "initial-admin-setup/4cbb89f5-a52c-465a-a657-65edbfd2ab6f/",
        initial_admin_password,
        name="initial_admin_password",
    ),
    path('admin/', admin.site.urls),
    path(
        "login/",
        auth_views.LoginView.as_view(
            template_name="accounts/login.html",
            authentication_form=EmailAuthenticationForm,
            redirect_authenticated_user=True,
        ),
        name="login",
    ),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("team-accounts/", team_accounts, name="team_accounts"),
    path("party-guide/", party_guide_hub, name="party_guide_hub"),
    path("party-guide/reply-generator/", enquiry_reply_generator, name="enquiry_reply_generator"),
    path("theme-library/", theme_library, name="theme_library"),
    path("theme-library/<slug:location_code>/", theme_library_location,
        name="theme_library_location"),
    path(
        "theme-library/<slug:location_code>/photos/<uuid:summary_id>/remove/",
        theme_library_photo_remove,
        name="theme_library_photo_remove",
    ),
    path(
        "theme-library/<slug:location_code>/photos/create/",
        theme_library_photo_create,
        name="theme_library_photo_create",
    ),
    path(
        "theme-library/<slug:location_code>/photos/direct/<uuid:photo_id>/",
        theme_library_direct_photo,
        name="theme_library_direct_photo",
    ),
    path(
        "theme-library/<slug:location_code>/photos/direct/<uuid:photo_id>/update/",
        theme_library_direct_photo_update,
        name="theme_library_direct_photo_update",
    ),
    path(
        "theme-library/<slug:location_code>/photos/direct/<uuid:photo_id>/remove/",
        theme_library_direct_photo_remove,
        name="theme_library_direct_photo_remove",
    ),
    path(
        "theme-library/<slug:location_code>/photos/summary/<uuid:summary_id>/update/",
        theme_library_summary_photo_update,
        name="theme_library_summary_photo_update",
    ),
    path("package-showcase/", package_showcase, name="package_showcase"),
    path(
        "team-accounts/setup/<uidb64>/<token>/",
        auth_views.PasswordResetConfirmView.as_view(
            template_name="accounts/staff_password_setup.html",
            form_class=StaffPasswordSetupForm,
            success_url=reverse_lazy("staff_password_setup_complete"),
        ),
        name="staff_password_setup",
    ),
    path(
        "team-accounts/setup/complete/",
        auth_views.PasswordResetCompleteView.as_view(
            template_name="accounts/staff_password_setup_complete.html"
        ),
        name="staff_password_setup_complete",
    ),
    path("", dashboard, name="dashboard"),
    path("enquiries/new/", new_store_enquiry, name="new_store_enquiry"),
    path("enquiries/", enquiry_list, name="enquiry_list"),
    path("party-summaries/", include("party_summaries.urls")),
    path("enquiries/<uuid:enquiry_id>/", enquiry_detail, name="enquiry_detail"),
    path("enquiries/<uuid:enquiry_id>/update/", update_enquiry, name="update_enquiry"),
    path("enquiries/<uuid:enquiry_id>/status/", quick_update_status, name="quick_update_status"),
    path("enquiries/<uuid:enquiry_id>/notes/", add_note, name="add_note"),
    path("enquiries/<uuid:enquiry_id>/images/", add_enquiry_images, name="add_enquiry_images"),
    path("enquiry-images/<uuid:image_id>/", enquiry_image, name="enquiry_image"),
    path("notes/<uuid:note_id>/delete/", delete_note, name="delete_note"),
    path("enquiries/<uuid:enquiry_id>/archive/", archive_enquiry, name="archive_enquiry"),
    path("enquiries/<uuid:enquiry_id>/follow-up/", reschedule_follow_up, name="reschedule_follow_up"),
    path("zumo-imports/", zumo_imports, name="zumo_imports"),
    path("api/zumo/conversations/<str:conversation_id>/", zumo_review_status, name="zumo_review_status"),
    path("api/zumo/import/", zumo_import, name="zumo_import"),
    path("api/zumo/ignore/", zumo_ignore, name="zumo_ignore"),
    path("api/zumo/duplicates/", zumo_duplicate_check, name="zumo_duplicate_check"),
    path("api/zumo/conversations/<str:conversation_id>/review-again/", zumo_review_again, name="zumo_review_again"),
    path("zumo-imports/extension/", extension_token_settings, name="extension_token_settings"),
]
