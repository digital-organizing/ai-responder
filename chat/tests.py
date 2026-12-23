from types import SimpleNamespace
from unittest import mock

from django.contrib.auth.models import Group, Permission, User
from django.test import TestCase

from chat.models import ChatBot, Field


class ChatTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.group = Group.objects.create(name="Gruppe")
        cls.bot = ChatBot.objects.create(
            name="Bot",
            slug="bot",
            group=cls.group,
            model="the-model",
            model_max_length=1000,
            output_max_length=1000,
            is_public=True,
            functions=[{"type": "function"}],
            system_prompt_template="In {sprache}",
            user_prompt_template="{question}",
        )
        Field.objects.create(bot=cls.bot, name="Sprache", slug="sprache")


class PublicChatTests(ChatTestCase):
    """The endpoints that other websites call from the browser."""

    def setUp(self):
        message = SimpleNamespace(content="Gruss und Spaß", tool_calls=None)
        client = mock.patch("chat.completion.openai.Client").start()
        self.create = client.return_value.chat.completions.create
        self.create.return_value = SimpleNamespace(choices=[SimpleNamespace(message=message)])
        mock.patch("chat.views.store_question").start()
        self.addCleanup(mock.patch.stopall)

    def test_answer_uses_the_bots_fields_and_tools(self):
        response = self.client.post(
            "/bot/",
            {"question": "Hallo?", "sprache": "Deutsch", "tool_choice": "required", "other": "x"},
        )
        self.assertEqual(response.json()["answer"], "Gruss und Spass")
        sent = self.create.call_args.kwargs
        self.assertEqual(sent["messages"][0]["content"], "In Deutsch")
        self.assertEqual(sent["messages"][-1]["content"], "Hallo?")
        self.assertEqual(sent["tools"], [{"type": "function"}])
        self.assertEqual(
            set(sent), {"messages", "model", "tools", "tool_choice", "reasoning_effort"}
        )

    def test_thread_starts_and_continues(self):
        started = self.client.post("/bot/thread/init/", {"question": "Hallo?", "other": "x"})
        thread = started.json()["threadId"]
        self.client.post(
            "/bot/thread/", {"question": "Und jetzt?", "threadId": thread, "other": "x"}
        )
        messages = self.client.get("/bot/thread/", {"pk": thread}).json()["messages"]
        self.assertEqual(
            [m["content"] for m in messages],
            ["Hallo?", "Gruss und Spass", "Und jetzt?", "Gruss und Spass"],
        )

    def test_any_website_may_call_it_but_without_cookies(self):
        with self.settings(CORS_ALLOW_ALL_ORIGINS=True):
            response = self.client.post(
                "/bot/", {"question": "Hallo?"}, headers={"Origin": "https://example.org"}
            )
        self.assertEqual(response["Access-Control-Allow-Origin"], "*")
        self.assertNotIn("Access-Control-Allow-Credentials", response)


class GroupTests(ChatTestCase):
    def test_fields_are_for_the_bots_group(self):
        user = User.objects.create_user("user")
        self.client.force_login(user)
        self.assertEqual(self.client.get("/bot/fields/").status_code, 403)
        self.assertEqual(self.client.get("/bot/manage/").status_code, 403)
        user.groups.add(self.group)
        self.assertContains(self.client.get("/bot/fields/"), "Sprache")

    def test_group_admins_manage_users_but_not_superusers(self):
        admin = User.objects.create_user("group-admin", is_staff=True)
        admin.groups.add(self.group)
        admin.user_permissions.set(Permission.objects.filter(codename__in=["view_user", "change_user"]))
        member = User.objects.create_user("member")
        superuser = User.objects.create_superuser("root")
        self.client.force_login(admin)

        def password_page(user):
            return self.client.get(f"/admin/auth/user/{user.pk}/password/").status_code

        self.assertEqual(password_page(member), 200)
        self.assertNotEqual(password_page(superuser), 200)
