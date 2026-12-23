# Create your views here.
import json

from django.contrib.auth.decorators import login_required
from django.core.exceptions import BadRequest, PermissionDenied
from django.http import HttpRequest, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from langdetect import detect

from chat.completion import generate_answer
from chat.message import store_question
from chat.models import ChatBot, Thread, Message
from context.search import get_documents, search
from context.serializers import DocumentSerializer
from core.mfa import public_view

import requests
import openai


def index_view(request: HttpRequest):
    return render(request, "index.html")


def pop_question(data: dict) -> str:
    # Scanners hit any path that matches <slug>/ without a question; answer
    # them with 400 instead of a KeyError (500).
    if "question" not in data:
        raise BadRequest("Missing question")
    return str(data.pop("question"))


def answer_options(bot: ChatBot, data: dict) -> dict:
    """The form fields that go into an answer: the bot's own fields, and
    whether to use its tools."""
    names = {field.slug for field in bot.field_set.all()} | {"tool_choice"}
    return {name: value for name, value in data.items() if name in names}


@public_view
@csrf_exempt
@require_POST
def answer_view(request: HttpRequest, slug):

    data = request.POST.dict()
    q = pop_question(data)[-10_000:]

    bot = get_object_or_404(ChatBot, slug=slug)
    docs = []
    scores = []

    data.pop("csrfmiddlewaretoken", "")
    if bot.context_provider:
        results = search(bot.context_provider.slug, q, limit=bot.context_limit)
        docs, scores = get_documents(results)

    answer, _ = generate_answer(q, bot, docs, **answer_options(bot, data))

    message: openai = answer.choices[0].message
    content = message.content or ""
    tools = message.tool_calls or []
    if len(tools) > 0:
        try:
            tools = json.loads(tools[0].function.arguments)
        except json.JSONDecodeError as er:
            tools = []

    thread = Thread.objects.create(bot=bot)
    msg = thread.message_set.create(
        content=q,
        role="user",
    )
    store_question(msg, bot)
    thread.message_set.create(
        content=content.replace("ß", "ss"),
        tools=tools,
        role="assistant",
    )
    serializer = DocumentSerializer(docs, many=True, )

    return JsonResponse(
        {"tools": tools, "answer": content.replace("ß", "ss"), "docs": serializer.data, "scores": scores}
    )


@login_required
def form_view(request):
    groups = request.user.groups.all()

    return render(
        request, "chat/form.html", {"groups": groups, "title": "Simple-Answers"}
    )


@login_required
def field_view(request, slug):
    bot = get_object_or_404(ChatBot, slug=slug)
    if not request.user.is_superuser and bot.group not in request.user.groups.all():
        raise PermissionDenied("You are not allowed to use this bot")

    return render(request, "chat/bot_form.html", {"bot": bot})


@public_view
@csrf_exempt
def determine_language(request):
    data = request.POST.dict()
    q = pop_question(data)

    return JsonResponse({"lang": detect(q)})


@login_required
def manage_view(request):
    groups = request.user.groups.all()
    return render(request, "manage.html", {"groups": groups, "title": "Manage"})


@login_required
def manage_chatbot(request, slug):
    bot = get_object_or_404(ChatBot, slug=slug)
    if not bot.group in request.user.groups.all():
        raise PermissionDenied("You are not allowed to manage this bot")

    return render(request, "chat/manage_bot.html", {"bot": bot})


@public_view
@csrf_exempt
@require_POST
def thread_init(request, slug):
    data = request.POST.dict()
    q = pop_question(data)[-10_000:]

    bot = get_object_or_404(ChatBot, slug=slug)
    docs = []

    data.pop("csrfmiddlewaretoken", "")

    if bot.context_provider:
        results = search(bot.context_provider.slug, q, limit=10)
        docs, _ = get_documents(results)

    answer, messages = generate_answer(q, bot, docs, **answer_options(bot, data))

    # Init the thread
    thread = Thread.objects.create(bot=bot)

    for message in messages:
        msg = thread.message_set.create(
            content=message["content"],
            role=message["role"],
        )

        if message["role"] == "user":
            store_question(msg, bot)

    message = answer.choices[0].message
    content = message.content or ""
    content = content.replace("ß", "ss")
    tools = message.tool_calls or []

    if len(tools) > 0:
        try:
            tools = json.loads(tools[0].function.arguments)
        except json.JSONDecodeError as er:
            tools = []

    thread.message_set.create(content=content, tools=tools, role="assistant")

    serializer = DocumentSerializer(docs, many=True)

    return JsonResponse(
        {
            "tools": tools,
            "answer": content,
            "docs": serializer.data,
            "threadId": thread.pk,
        }
    )


@public_view
@csrf_exempt
def thread_continue(request, slug):

    if request.method == "GET":
        thread_id = request.GET.get("pk")
        thread = Thread.objects.get(pk=thread_id)
        return JsonResponse({"messages": thread.messages()[1:]})

    data = request.POST.dict()

    data.pop("csrfmiddlewaretoken", "")

    q = pop_question(data)[-10_000:]

    bot = get_object_or_404(ChatBot, slug=slug)
    docs = []

    if bot.context_provider:
        results = search(bot.context_provider.slug, q, limit=10)
        docs, _ = get_documents(results)

    thread = Thread.objects.get(pk=data.pop("threadId"))
    messages = thread.messages()

    answer, messages = generate_answer(
        q, bot, docs, messages=messages, **answer_options(bot, data)
    )

    message = answer.choices[0].message
    content = message.content or ""

    content = content.replace("ß", "ss")
    tools = message.tool_calls or []

    if len(tools) > 0:
        try:
            tools = json.loads(tools[0].function.arguments)
        except json.JSONDecodeError as er:
            tools = []

    msg = messages[-1]

    msg = thread.message_set.create(role=msg["role"], content=msg["content"])
    store_question(msg, bot)

    thread.message_set.create(role="assistant", content=content, tools=tools)

    serializer = DocumentSerializer(docs, many=True)

    return JsonResponse(
        {
            "tools": tools,
            "answer": content,
            "docs": serializer.data,
            "threadId": thread.pk,
        }
    )
