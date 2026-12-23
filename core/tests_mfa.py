"""The two-factor login (core/mfa.py), with and without MFA_REQUIRED."""

import time
from base64 import b64encode
from unittest import mock

from django.contrib.auth.models import Group, Permission, User
from django.test import TestCase, override_settings
from django.urls import reverse
from django_otp.oath import totp
from django_otp.plugins.otp_totp.models import TOTPDevice
from rest_framework.authtoken.models import Token

from chat.models import ChatBot
from context.models import Collection
from core import mfa

PASSWORD = "pw-12345678"


def code_for(device: TOTPDevice) -> str:
    return f"{totp(device.bin_key, step=device.step, t0=device.t0, digits=device.digits):06d}"


def allow_retry(device: TOTPDevice) -> None:
    """A wrong code blocks the next one for a moment."""
    TOTPDevice.objects.filter(pk=device.pk).update(
        throttling_failure_timestamp=None, throttling_failure_count=0
    )


class MfaTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="sandro", password=PASSWORD, is_staff=True, is_superuser=True
        )

    def login_password(self, login="login", next_url=None):
        data = {"username": "sandro", "password": PASSWORD}
        if next_url:
            data["next"] = next_url
        return self.client.post(reverse(login), data)

    def login_with_code(self, device):
        self.login_password()
        return self.client.post(reverse("mfa_verify"), {"code": code_for(device)})

    def confirmed_device(self) -> TOTPDevice:
        return TOTPDevice.objects.create(user=self.user, name="App", confirmed=True)

    def assertGoesTo(self, response, url):
        self.assertRedirects(response, url, fetch_redirect_response=False)

    def assertLoggedOut(self):
        self.assertNotIn("_auth_user_id", self.client.session)


class LoginTests(MfaTestCase):
    def test_without_authenticator_the_password_is_enough(self):
        for login, target in (("login", "/"), ("admin:login", "/admin/")):
            with self.subTest(login):
                self.assertGoesTo(self.login_password(login), target)
                self.assertIn("_auth_user_id", self.client.session)
                self.client.logout()

    def test_every_login_asks_for_the_code(self):
        self.confirmed_device()
        # By address, as a login under one of them must not lead past the code.
        for url in ("/accounts/login/", "/admin/login/"):
            with self.subTest(url):
                response = self.client.post(url, {"username": "sandro", "password": PASSWORD})
                self.assertGoesTo(response, reverse("mfa_verify"))
                self.assertLoggedOut()

    def test_code_finishes_the_login(self):
        device = self.confirmed_device()
        self.login_password("admin:login", next_url="/admin/chat/chatbot/")
        self.assertContains(self.client.get(reverse("mfa_verify")), "Bestätigungscode")

        wrong = self.client.post(reverse("mfa_verify"), {"code": "000000"})
        self.assertEqual(wrong.status_code, 200)
        self.assertLoggedOut()

        allow_retry(device)
        right = self.client.post(reverse("mfa_verify"), {"code": code_for(device)})
        self.assertGoesTo(right, "/admin/chat/chatbot/")
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.user.pk)

    def test_wrong_codes_are_slowed_down(self):
        device = self.confirmed_device()
        self.login_password()
        self.client.post(reverse("mfa_verify"), {"code": "000000"})
        self.client.post(reverse("mfa_verify"), {"code": code_for(device)})
        self.assertLoggedOut()

    def test_code_step_needs_the_password_step_first(self):
        self.confirmed_device()
        self.assertGoesTo(self.client.get(reverse("mfa_verify")), reverse("login"))

    def test_code_step_expires(self):
        device = self.confirmed_device()
        self.login_password()
        session = self.client.session
        session[mfa.PENDING_KEY]["at"] = time.time() - mfa.PENDING_TIMEOUT - 1
        session.save()
        response = self.client.post(reverse("mfa_verify"), {"code": code_for(device)})
        self.assertGoesTo(response, reverse("login"))
        self.assertLoggedOut()

    def test_disabled_user_cannot_finish_the_login(self):
        device = self.confirmed_device()
        self.login_password()
        User.objects.filter(pk=self.user.pk).update(is_active=False)
        self.client.post(reverse("mfa_verify"), {"code": code_for(device)})
        self.assertLoggedOut()

    def test_redirect_after_the_code_stays_on_the_site(self):
        device = self.confirmed_device()
        self.login_password(next_url="https://evil.example.org/")
        response = self.client.post(reverse("mfa_verify"), {"code": code_for(device)})
        self.assertGoesTo(response, "/")

    def test_unconfirmed_authenticator_does_not_change_the_login(self):
        TOTPDevice.objects.create(user=self.user, name="App", confirmed=False)
        self.assertGoesTo(self.login_password(), "/")


class SetupTests(MfaTestCase):
    def test_setup_confirms_the_authenticator_with_a_code(self):
        self.client.force_login(self.user)
        page = self.client.get(reverse("mfa_setup"))
        self.assertContains(page, "<svg")
        self.assertNotContains(page, "posthog")
        pending = TOTPDevice.objects.get(user=self.user)
        self.assertFalse(pending.confirmed)
        # Reloading keeps the same, not yet confirmed key.
        self.client.get(reverse("mfa_setup"))
        self.assertEqual(TOTPDevice.objects.get(user=self.user).key, pending.key)

        self.client.post(reverse("mfa_setup"), {"code": code_for(pending)})
        pending.refresh_from_db()
        self.assertTrue(pending.confirmed)

    def test_turning_off_needs_a_current_code(self):
        device = self.confirmed_device()
        self.client.force_login(self.user)
        self.client.post(reverse("mfa_setup"), {"code": "000000"})
        self.assertTrue(TOTPDevice.objects.filter(pk=device.pk).exists())

        allow_retry(device)
        self.client.post(reverse("mfa_setup"), {"code": code_for(device)})
        self.assertFalse(TOTPDevice.objects.filter(user=self.user).exists())

    def test_setup_needs_a_login(self):
        response = self.client.get(reverse("mfa_setup"))
        self.assertGoesTo(response, "/accounts/login/?next=/accounts/mfa/")

    def test_link_to_the_setup(self):
        self.assertNotContains(self.client.get("/context/"), reverse("mfa_setup"))
        self.client.force_login(self.user)
        self.assertContains(self.client.get("/context/"), reverse("mfa_setup"))
        self.assertContains(self.client.get("/baton/app-list-json/"), reverse("mfa_setup"))


class AuthenticatorAdminTests(MfaTestCase):
    def test_superuser_removes_an_authenticator_without_seeing_its_key(self):
        device = self.confirmed_device()
        self.client.force_login(self.user)
        page = self.client.get(f"/admin/otp_totp/totpdevice/{device.pk}/change/")
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, device.key)

        self.client.post(f"/admin/otp_totp/totpdevice/{device.pk}/delete/", {"post": "yes"})
        self.assertFalse(TOTPDevice.objects.exists())

    def test_other_staff_cannot_open_authenticators(self):
        device = self.confirmed_device()
        staff = User.objects.create_user("staff", is_staff=True)
        staff.user_permissions.set(Permission.objects.filter(content_type__app_label="otp_totp"))
        self.client.force_login(staff)
        for page in ("change", "delete"):
            response = self.client.get(f"/admin/otp_totp/totpdevice/{device.pk}/{page}/")
            self.assertEqual(response.status_code, 403)


@override_settings(MFA_REQUIRED=True)
class RequiredTests(MfaTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        group = Group.objects.create(name="g")
        cls.collection = Collection.objects.create(slug="closed", group=group, require_auth=True)
        cls.bot = ChatBot.objects.create(
            name="Bot",
            slug="bot",
            group=group,
            model="m",
            model_max_length=1,
            output_max_length=1,
            is_public=True,
            functions=[],
        )

    def test_without_authenticator_only_the_setup_and_logout_open(self):
        self.assertGoesTo(self.login_password(), "/")
        for url in ("/", "/manage/", "/admin/", "/insights/messages/", "/accounts/password_change/"):
            with self.subTest(url):
                self.assertGoesTo(self.client.get(url), reverse("mfa_setup"))
        self.assertGoesTo(self.client.post("/manage/"), reverse("mfa_setup"))
        self.assertContains(self.client.get(reverse("mfa_setup")), "<svg")
        self.client.post(reverse("logout"))
        self.assertLoggedOut()

    def test_setup_opens_the_site(self):
        self.login_password()
        self.client.get(reverse("mfa_setup"))
        self.client.post(
            reverse("mfa_setup"), {"code": code_for(TOTPDevice.objects.get(user=self.user))}
        )
        self.assertEqual(self.client.get("/manage/").status_code, 200)
        self.assertEqual(self.client.get("/admin/").status_code, 200)

    def test_login_with_a_code_opens_the_site(self):
        self.assertGoesTo(self.login_with_code(self.confirmed_device()), "/")
        self.assertEqual(self.client.get("/manage/").status_code, 200)

    def test_session_from_before_the_authenticator_logs_in_again(self):
        self.client.force_login(self.user)
        self.confirmed_device()
        self.assertGoesTo(self.client.get("/manage/"), "/accounts/login/?next=/manage/")
        self.assertLoggedOut()

    def test_scripts_get_403(self):
        self.client.force_login(self.user)
        for headers in (
            {"X-Requested-With": "XMLHttpRequest"},
            {"Sec-Fetch-Dest": "empty"},
            {"Accept": "application/json"},
        ):
            with self.subTest(headers):
                self.assertEqual(self.client.get("/bot/fields/", headers=headers).status_code, 403)
        self.confirmed_device()
        response = self.client.get("/bot/fields/", headers={"Accept": "application/json"})
        self.assertEqual(response.status_code, 403)

    def test_turning_off_is_not_possible(self):
        device = self.confirmed_device()
        self.login_with_code(device)
        self.assertNotContains(self.client.get(reverse("mfa_setup")), "mfa-disable")
        # A code works once; make the next one valid again.
        TOTPDevice.objects.update(last_t=-1)
        self.client.post(reverse("mfa_setup"), {"code": code_for(device)})
        self.assertTrue(TOTPDevice.objects.filter(pk=device.pk).exists())

    def test_public_pages_stay_open(self):
        self.assertEqual(self.client.get("/context/").status_code, 200)
        text = {"question": "Wie geht es dir heute, und was machst du morgen?"}
        # Also for somebody whose session is held back elsewhere.
        for logged_in in (False, True):
            if logged_in:
                self.client.force_login(self.user)
            with self.subTest(logged_in=logged_in):
                response = self.client.post("/detect-language/", text)
                self.assertEqual(response.json(), {"lang": "de"})

    def test_token_works_and_a_held_back_session_does_not(self):
        url = "/context/search/?collection=closed&question=x"
        token = Token.objects.create(user=self.user)
        with (
            mock.patch("context.views.search", return_value=[]),
            mock.patch("context.views.get_documents", return_value=([], [])),
        ):
            allowed = self.client.get(url, headers={"Authorization": f"Token {token.key}"})
            self.assertEqual(allowed.status_code, 200)
            self.client.force_login(self.user)
            for authorization in ("", "Other x"):
                with self.subTest(authorization):
                    held = self.client.get(url, headers={"Authorization": authorization})
                    self.assertIn(held.status_code, (401, 403))

    def test_basic_authentication_is_unchanged(self):
        """Scripts may use it for the search; it does not know the code."""
        credentials = b64encode(f"sandro:{PASSWORD}".encode()).decode()
        with (
            mock.patch("context.views.search", return_value=[]),
            mock.patch("context.views.get_documents", return_value=([], [])),
        ):
            response = self.client.get(
                "/context/search/?collection=closed&question=x",
                headers={"Authorization": f"Basic {credentials}"},
            )
        self.assertEqual(response.status_code, 200)
