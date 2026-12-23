"""The chat layer, the agent layer and the example that joins them. No network, no AI."""
import asyncio
import sys
from types import SimpleNamespace as NS

import discord
import pytest

from agents.base import Agent, Answer, CommandAgent
from chat.base import Button, ChatError, Click, Message, Place, Ref, split_text
from chat.discord_app import DiscordChat
from chat.memory import MemoryChat
from examples.minimal_bot import MinimalBot

HERE = Place("room")


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 10))


async def until(check):
    while not check():
        await asyncio.sleep(0.01)


# --- what holds for every app ---
def test_split_keeps_every_word_and_the_limit():
    text = "\n".join(f"line {i} " + "word " * (i % 9) for i in range(60)) + "x" * 250
    pieces = split_text(text, 100)
    assert all(0 < len(p) <= 100 for p in pieces)
    assert "".join("".join(pieces).split()) == "".join(text.split())
    assert split_text("", 100) == [""]


def test_long_text_has_its_buttons_under_the_last_piece():
    async def go():
        chat = MemoryChat({})
        refs = await chat.send(HERE, "word " * 50, [Button("Yes", "yes")])
        assert len(refs) > 1
        assert [bool(chat.shown[r][1]) for r in refs] == [False] * (len(refs) - 1) + [True]
    run(go())


def test_nobody_listed_means_nobody():
    chat = MemoryChat({"room": {"ada"}})
    assert chat.allows(HERE, "ada") and chat.allows(Place("room", "a thread"), "ada")
    assert not chat.allows(HERE, "bob") and not chat.allows(Place("other"), "ada")


# --- Discord, with a stand-in for its client ---
class FakeChannel:
    def __init__(self):
        self.sent, self.partial = [], NS(edits=[])

        async def edit(**kw):
            self.partial.edits.append(kw)

        async def create_thread(**kw):
            raise discord.HTTPException(NS(status=400, reason="", headers={}), {"code": 160004, "message": "has one"})
        self.partial.edit, self.partial.create_thread = edit, create_thread

    async def send(self, text=None, **kw):
        self.sent.append((text, kw))
        return NS(id=500 + len(self.sent))

    def get_partial_message(self, _id):
        return self.partial


@pytest.fixture
def app(tmp_path):
    chat = DiscordChat("no-token", {"1": {"7"}}, tmp_path / "in")
    channel = FakeChannel()
    chat.client = NS(get_channel=lambda cid: channel)
    chat.got = []

    async def handler(event):
        chat.got.append(event)
    chat.handler = handler
    return chat, channel


def incoming(author=7, text="hi", channel=None, bot=False, attachments=()):
    return NS(id=99, channel=channel or NS(id=1), author=NS(id=author, bot=bot, display_name="Ada"), content=text,
              type=discord.MessageType.default, reference=None, attachments=list(attachments))


def test_discord_hears_only_who_is_listed(app):
    chat, _ = app
    for msg in (incoming(author=8), incoming(channel=NS(id=2)), incoming(bot=True), incoming(text="yes")):
        run(chat.on_message(msg))
    assert chat.got == [Message(Ref(Place("1"), "99"), "7", "Ada", "yes")]


def test_discord_thread_belongs_to_its_channel(app):
    chat, _ = app
    thread = object.__new__(discord.Thread)
    thread.id, thread.parent_id = 55, 1
    run(chat.on_message(incoming(channel=thread)))
    assert chat.got[0].ref.place == Place("1", "55")


def test_discord_file_names_cannot_leave_the_folder(app):
    chat, _ = app

    async def save(dest):
        dest.write_bytes(b"x")
    run(chat.on_message(incoming(attachments=[NS(id=3, filename="../../.bashrc", save=save)])))
    path = chat.got[0].files[0]
    assert path.parent == chat.downloads and path.read_bytes() == b"x"


def test_discord_buttons_send_click_and_disappear(app):
    chat, channel = app

    async def go():
        ref = (await chat.send(Place("1"), "Deploy?", [Button("Yes", "yes")], reply_to="99"))[0]
        _, extra = channel.sent[0]
        assert [b.custom_id for b in extra["view"].children] == ["yes"] and extra["reference"].message_id == 99
        done = []

        async def defer():
            done.append("defer")

        async def whisper(text, ephemeral):
            done.append(ephemeral)
        for user in (8, 7):
            await chat.on_interaction(NS(type=discord.InteractionType.component, channel=NS(id=1), data={"custom_id": "yes"},
                                         user=NS(id=user, display_name="Ada"), message=NS(id=int(ref.id)),
                                         response=NS(defer=defer, send_message=whisper)))
        assert done == [True, "defer"] and chat.got == [Click(ref, "7", "Ada", "yes")]
        await chat.edit(ref, "Deployed")
        assert channel.partial.edits == [{"content": "Deployed", "view": None}]
    run(go())


def test_discord_uses_the_thread_that_is_there(app):
    chat, _ = app
    assert run(chat.open_thread(Ref(Place("1"), "99"), "Work")) == Place("1", "99")


def test_a_missing_file_is_said_plainly(app, tmp_path):
    for chat in (app[0], MemoryChat({})):
        with pytest.raises(ChatError, match="file not found"):
            run(chat.send_file(Place("1"), tmp_path / "nothing.pdf"))


# --- agents ---
def command_agent(tmp_path, code):
    backend = {"first": f"{sys.executable} -c {{prompt}}", "continue": f"{sys.executable} -c {{prompt}} again",
               "rate_limit_patterns": ["hit your limit"], "auth_patterns": ["/login"]}
    return CommandAgent("py", backend, "m", str(tmp_path)), code


@pytest.mark.parametrize("code, problem", [
    ("print('about rate limits: hit your limit')", None),
    ("print('You have hit your limit'); raise SystemExit(1)", "limit"),
    ("print('run /login'); raise SystemExit(1)", "login"),
    ("raise SystemExit(3)", "failed")])
def test_agent_says_what_went_wrong(tmp_path, code, problem):
    agent, code = command_agent(tmp_path, code)
    assert run(agent.ask(code)).problem == problem


def test_a_prompt_stays_one_word_and_is_filled_in_once(tmp_path):
    agent, _ = command_agent(tmp_path, "")
    prompt = "'; rm -rf / # {model} \"$(id)\""
    assert agent.command(prompt, resume=True)[1:] == ["-c", prompt, "again"]


def test_stop_reaches_what_the_agent_started(tmp_path):
    late = tmp_path / "late"
    agent, code = command_agent(
        tmp_path, f"import subprocess; open('up', 'w').close(); subprocess.run(['sh', '-c', 'sleep 1; touch {late}'])")

    async def go():
        job = asyncio.create_task(agent.ask(code))
        await until((tmp_path / "up").exists)
        await agent.stop()
        assert (await job).problem == "stopped"
        await asyncio.sleep(1.3)
        assert not late.exists()
    run(go())


# --- the example ---
class FakeAgent(Agent):
    def __init__(self):
        self.asked, self.stopping = [], asyncio.Event()

    async def ask(self, prompt, resume=False):
        self.asked.append((prompt, resume))
        if "slow" in prompt:
            await self.stopping.wait()
            return Answer("", "stopped")
        return Answer(f"done {len(self.asked)}")

    async def stop(self):
        self.stopping.set()


def test_minimal_bot_answers_in_order_and_can_be_stopped():
    async def go():
        chat, agent = MemoryChat({"room": {"ada"}}), FakeAgent()
        bot = MinimalBot(chat, agent, every=0.02)
        task = asyncio.create_task(bot.run())
        await chat.write(HERE, "ada", "first")
        await chat.write(HERE, "ada", "slow")
        await chat.write(HERE, "ada", "third")
        await chat.write(HERE, "bob", "let me in")
        await until(lambda: len(agent.asked) == 2 and any(kind == "edit" for kind, *_ in chat.log))
        assert chat.shown[bot.status][1] == (Button("Stop", "stop"),)
        await chat.click(bot.status, "ada", "stop")
        await until(lambda: len(chat.shown) == 3)
        assert [text for text, _ in chat.shown.values()] == ["done 1", "Stopped.", "done 3"]
        assert agent.asked == [("ada: first", False), ("ada: slow", True), ("ada: third", True)]
        await chat.close()
        await task
    run(go())
