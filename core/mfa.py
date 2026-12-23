"""Optional two-factor login with a TOTP authenticator app.

Without a confirmed authenticator, users log in with their password as
before. With one, the password only gets them to a second step that asks for
the current code; they are logged in once the code is right. Each user sets
it up (or turns it off) on the page «Zwei-Faktor-Authentifizierung». A
superuser can remove a lost authenticator in the admin.

With MFA_REQUIRED, MfaRequiredMiddleware holds every session back until it
has passed the second step.
"""

import io
import time
from base64 import b32encode

import qrcode
import qrcode.image.svg
from django import forms
from django.conf import settings
from django.contrib import admin, messages
from django.contrib.admin.forms import AdminAuthenticationForm
from django.contrib.auth import REDIRECT_FIELD_NAME, get_user_model, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import AnonymousUser
from django.contrib.auth.views import LoginView, redirect_to_login
from django.http import HttpResponseRedirect, JsonResponse
from django.shortcuts import redirect, render, resolve_url
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext_lazy as _
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django_otp import login as otp_login
from django_otp.plugins.otp_totp.models import TOTPDevice

# The user who passed the password step, waiting for the code.
PENDING_KEY = "mfa_pending"
# Seconds the code step stays open after the password step.
PENDING_TIMEOUT = 300


def confirmed_device(user) -> TOTPDevice | None:
    return TOTPDevice.objects.filter(user=user, confirmed=True).first()


class CodeForm(forms.Form):
    code = forms.CharField(
        label=_("Bestätigungscode"),
        max_length=8,
        widget=forms.TextInput(
            attrs={
                "autocomplete": "one-time-code",
                "inputmode": "numeric",
                "autofocus": True,
            }
        ),
        help_text=_("Der 6-stellige Code aus der Authenticator-App."),
    )

    def __init__(self, *args, device: TOTPDevice, **kwargs):
        super().__init__(*args, **kwargs)
        self.device = device

    def clean_code(self) -> str:
        code = self.cleaned_data["code"].replace(" ", "")
        if not self.device.verify_is_allowed()[0]:
            raise forms.ValidationError(
                _("Zu viele falsche Codes. Bitte kurz warten und erneut versuchen.")
            )
        if not self.device.verify_token(code):
            raise forms.ValidationError(_("Der Code stimmt nicht."))
        return code


class PasswordStepView(LoginView):
    """A login that stops after the password when the user has an
    authenticator: the code step logs them in."""

    def form_valid(self, form):
        user = form.get_user()
        if confirmed_device(user) is None:
            return super().form_valid(form)
        self.request.session[PENDING_KEY] = {
            "user": user.pk,
            "backend": user.backend,
            "next": self.get_success_url(),
            "at": time.time(),
        }
        return redirect("mfa_verify")


class AdminPasswordStepView(PasswordStepView):
    def get_default_redirect_url(self):
        # Without a usable ?next=, the admin rather than LOGIN_REDIRECT_URL.
        return reverse("admin:index")


@sensitive_post_parameters()
@never_cache
def admin_login_view(request):
    """The admin login (as AdminSite.login) with the second step."""
    site = admin.site
    if request.method == "GET" and site.has_permission(request):
        return HttpResponseRedirect(reverse("admin:index"))
    context = {
        **site.each_context(request),
        "title": _("Log in"),
        "subtitle": None,
        "app_path": request.get_full_path(),
        "username": request.user.get_username(),
    }
    if REDIRECT_FIELD_NAME not in request.GET and REDIRECT_FIELD_NAME not in request.POST:
        context[REDIRECT_FIELD_NAME] = reverse("admin:index")
    request.current_app = site.name
    return AdminPasswordStepView.as_view(
        extra_context=context,
        authentication_form=site.login_form or AdminAuthenticationForm,
        template_name=site.login_template or "admin/login.html",
    )(request)


def pending_user(request):
    pending = request.session.get(PENDING_KEY)
    if not pending or time.time() - pending["at"] > PENDING_TIMEOUT:
        request.session.pop(PENDING_KEY, None)
        return None, None
    user = get_user_model().objects.filter(pk=pending["user"], is_active=True).first()
    return user, pending


@sensitive_post_parameters()
@never_cache
def verify_view(request):
    """Second step of the login: the code of the user's authenticator."""
    user, pending = pending_user(request)
    if user is None:
        messages.info(request, _("Bitte erneut anmelden."))
        return redirect("login")
    device = confirmed_device(user)
    if device is None:
        # Removed meanwhile, e.g. by a superuser: the password was enough.
        request.session.pop(PENDING_KEY, None)
        login(request, user, backend=pending["backend"])
        return HttpResponseRedirect(safe_next(request, pending["next"]))

    form = CodeForm(request.POST or None, device=device)
    if request.method == "POST" and form.is_valid():
        request.session.pop(PENDING_KEY, None)
        login(request, user, backend=pending["backend"])
        otp_login(request, device)
        return HttpResponseRedirect(safe_next(request, pending["next"]))

    return render(
        request,
        "registration/mfa_verify.html",
        {"title": _("Bestätigungscode"), "form": form},
    )


def safe_next(request, url: str) -> str:
    if url and url_has_allowed_host_and_scheme(
        url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return url
    return resolve_url(settings.LOGIN_REDIRECT_URL)


def qr_svg(data: str) -> str:
    image = qrcode.make(data, image_factory=qrcode.image.svg.SvgPathImage, box_size=8)
    buffer = io.BytesIO()
    image.save(buffer)
    return buffer.getvalue().decode()


def secret_text(device: TOTPDevice) -> str:
    """The key in base32 as typed into an app, in groups of four."""
    key = b32encode(device.bin_key).decode().rstrip("=")
    return " ".join(key[i : i + 4] for i in range(0, len(key), 4))


@sensitive_post_parameters()
@login_required
@never_cache
def setup_view(request):
    """Set up, or turn off, the user's authenticator."""
    context = {
        "title": _("Zwei-Faktor-Authentifizierung"),
        "required": settings.MFA_REQUIRED,
    }
    device = confirmed_device(request.user)

    if device is not None:
        if settings.MFA_REQUIRED:
            return render(request, "registration/mfa_setup.html", {**context, "active": True})
        form = CodeForm(request.POST or None, device=device)
        if request.method == "POST" and form.is_valid():
            TOTPDevice.objects.filter(user=request.user).delete()
            messages.success(request, _("Die Zwei-Faktor-Authentifizierung ist ausgeschaltet."))
            return redirect("mfa_setup")
        return render(
            request,
            "registration/mfa_setup.html",
            {**context, "active": True, "form": form},
        )

    # A new authenticator counts only once a code from it is confirmed.
    pending = TOTPDevice.objects.filter(user=request.user, confirmed=False).first()
    if pending is None:
        pending = TOTPDevice.objects.create(
            user=request.user, confirmed=False, name="Authenticator"
        )
    form = CodeForm(request.POST or None, device=pending)
    if request.method == "POST" and form.is_valid():
        pending.confirmed = True
        pending.save(update_fields=["confirmed"])
        otp_login(request, pending)
        messages.success(request, _("Die Zwei-Faktor-Authentifizierung ist eingerichtet."))
        return redirect("mfa_setup")
    return render(
        request,
        "registration/mfa_setup.html",
        {
            **context,
            "active": False,
            "form": form,
            "qr_svg": qr_svg(pending.config_url),
            "secret": secret_text(pending),
        },
    )


def public_view(view):
    """Mark a view that needs no login. With MFA_REQUIRED, a session that has
    not passed the second step gets what an anonymous visitor gets there."""
    view.mfa_public = True
    return view


def wants_json(request) -> bool:
    """A script's request, which cannot follow a redirect to a page."""
    accept = request.headers.get("Accept", "")
    return (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or request.headers.get("Sec-Fetch-Dest") == "empty"
        or request.content_type == "application/json"
        or ("application/json" in accept and "text/html" not in accept)
    )


class MfaRequiredMiddleware:
    """With MFA_REQUIRED, let a session do nothing before the second step.

    Runs after OTPMiddleware. Anonymous requests pass: the views and DRF's
    token authentication decide about those.
    """

    LOGOUT_VIEWS = {"logout", "admin:logout"}
    LOGIN_VIEWS = {"login", "admin_login", "admin:login", "mfa_verify"}

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        if not settings.MFA_REQUIRED:
            return None
        user = request.user
        if not user.is_authenticated or user.is_verified():
            return None

        if getattr(view_func, "mfa_public", False):
            request.user = AnonymousUser()
            return None
        name = request.resolver_match.view_name
        if name in self.LOGOUT_VIEWS or name in self.LOGIN_VIEWS:
            return None

        if confirmed_device(user) is not None:
            # A session from before the authenticator, or from another way in.
            if wants_json(request):
                return JsonResponse({"detail": "Two-factor login required."}, status=403)
            logout(request)
            return redirect_to_login(request.get_full_path())

        if name == "mfa_setup":
            return None
        if wants_json(request):
            return JsonResponse({"detail": "Two-factor setup required."}, status=403)
        return redirect("mfa_setup")
