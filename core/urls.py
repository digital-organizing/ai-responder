"""
URL configuration for core project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/4.2/topics/http/urls/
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
from django.urls import include, path

from core import mfa


def error_view(request):
    return f"This is: {1/0}"


urlpatterns = [
    # Both logins with the optional second step (core/mfa.py), in place of the
    # admin's own and the one in django.contrib.auth.urls.
    path("admin/login/", mfa.admin_login_view, name="admin_login"),
    path("accounts/login/", mfa.PasswordStepView.as_view(), name="login"),
    path("accounts/login/code/", mfa.verify_view, name="mfa_verify"),
    path("accounts/mfa/", mfa.setup_view, name="mfa_setup"),
    path("admin/", admin.site.urls),
    path("baton/", include("baton.urls")),
    path("context/", include("context.urls")),
    path("accounts/", include("django.contrib.auth.urls")),
    path("insights/", include("insights.urls")),
    path("", include("chat.urls")),
]
