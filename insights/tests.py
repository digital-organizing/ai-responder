import io

from django.contrib.auth.models import Group, User
from django.test import TestCase
from openpyxl import load_workbook

from chat.models import ChatBot, Thread


class InsightsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.group = Group.objects.create(name="Gruppe")
        bot = ChatBot.objects.create(
            name="Bot",
            slug="bot",
            group=cls.group,
            model="m",
            model_max_length=1,
            output_max_length=1,
            is_public=True,
            functions=[],
        )
        cls.thread = Thread.objects.create(bot=bot)
        cls.message = cls.thread.message_set.create(role="user", content="=1+1")
        cls.user = User.objects.create_user("user")

    def test_threads_and_messages_are_for_the_bots_group(self):
        self.client.force_login(self.user)
        for url in (f"/insights/threads/{self.thread.pk}/", f"/insights/messages/{self.message.pk}/"):
            with self.subTest(url):
                self.assertEqual(self.client.get(url).status_code, 403)
        self.user.groups.add(self.group)
        response = self.client.get(f"/insights/threads/{self.thread.pk}/")
        self.assertContains(response, "=1+1")

    def test_export_keeps_messages_as_text(self):
        self.user.groups.add(self.group)
        self.client.force_login(self.user)
        response = self.client.get("/insights/messages/export/")
        cell = load_workbook(io.BytesIO(response.content)).active["B2"]
        self.assertEqual((cell.value, cell.data_type), ("=1+1", "s"))
