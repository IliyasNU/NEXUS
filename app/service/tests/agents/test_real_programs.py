"""What the contract promises about Claude Code and Codex, asked from the installed programs (probe-results.md).

No account, no quota: real_lab.py explains how.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
from real_lab import Talk, both, processes, remove, run, temporary

from nexus2 import adapters
from nexus2.core.types import SessionGone

WAIT = {"claude": "sleep {0}; echo done", "codex": "Start-Sleep {0}; echo done"}
Test = Callable[[Path], Awaitable[None]]


@pytest.fixture
def root():
    folder = temporary()
    yield folder
    remove(folder)


def play(test: Awaitable[None]) -> None:
    asyncio.run(asyncio.wait_for(test, 80))


@pytest.mark.parametrize("agent", both)
def test_a_message_in_the_middle_of_a_command_is_used_in_the_same_turn(agent, root):
    async def test():
        async with Talk(agent, [run(agent, WAIT[agent].format(3)), {"text": "Готово"}], root) as talk:
            await talk.say("Сделай")
            await talk.until("tool.started")
            began = time.monotonic()
            how = await talk.session.send("ОРАНЖЕВЫЙ", "now", message_id="m2", turn_id="t2")
            assert how == "steered" and time.monotonic() - began < 2  # the answer does not wait for the command
            again = await talk.session.send("ОРАНЖЕВЫЙ", "now", message_id="m2", turn_id="t2")
            assert again == "steered"
            await talk.until("turn.finished")
            assert talk.types().count("turn.started") == 1
            first, second = talk.requests()
            assert "ОРАНЖЕВЫЙ" not in json.dumps(first, ensure_ascii=False)
            assert json.dumps(second, ensure_ascii=False).count("ОРАНЖЕВЫЙ") == 1

    play(test())


@pytest.mark.parametrize("agent", both)
def test_no_is_an_answer_and_not_the_end(agent, root):
    async def test():
        script = [run(agent, "echo x > file.txt"), {"text": "Хорошо, не буду"}, {"text": "Дальше"}]
        async with Talk(agent, script, root) as talk:
            talk.allow = None
            await talk.say("Создай файл")
            asked = (await talk.until("permission.asked")).data
            assert (asked["action"], asked["command"]) == ("command", "echo x > file.txt")
            assert "risk" not in asked  # only the core decides
            await asyncio.sleep(0.5)
            assert not list(talk.project.iterdir())
            await talk.session.answer(asked["permission_id"], False, "сначала покажи план")
            assert (await talk.until("turn.finished")).data["outcome"] == "completed"
            assert not list(talk.project.iterdir())
            if agent == "claude":  # Codex gets the note as a message, which may arrive with a later request
                assert "сначала покажи план" in json.dumps(talk.requests()[1], ensure_ascii=False)
            await talk.say("Дальше")
            await talk.until("turn.finished", 2)

    play(test())


@pytest.mark.parametrize("agent", both)
def test_stop_leaves_no_process_and_the_conversation_goes_on(agent, root):
    mark = f"nexus{os.getpid()}mark"
    lines = {
        "claude": f"(sleep 61; echo {mark}) & bash -c 'sleep 62; echo {mark}'",
        "codex": f'powershell -NoProfile -Command "Start-Sleep 62; echo {mark}"',
    }

    async def test():
        async with Talk(agent, [run(agent, lines[agent]), {"text": "Снова тут"}], root) as talk:
            await talk.say("Запусти")
            await talk.until("tool.started")
            async with asyncio.timeout(20):
                while not await asyncio.to_thread(processes, mark):
                    await asyncio.sleep(0.1)
            began = time.monotonic()
            await talk.session.stop()
            assert time.monotonic() - began < 5
            assert not await asyncio.to_thread(processes, mark)
            assert (await talk.until("turn.finished")).data["outcome"] == "stopped"
            await sent_after_stop(talk)
            assert talk.types().count("turn.started") == talk.types().count("turn.finished") == 2

    async def sent_after_stop(talk):
        try:
            await talk.say("Дальше", "now")
        except SessionGone:  # allowed: the core opens the session again
            last = talk.seen[-1].n
            await talk.open(talk.session.native_id)
            talk.seen.append(talk.seen[-1].__class__(0, "", "restarted", {"after": last}))
            await talk.say("Дальше", "now")
        await talk.until("turn.finished", 2)
        assert talk.seen[-1].data["outcome"] == "completed"

    play(test())


@pytest.mark.parametrize("agent", both)
def test_a_new_process_knows_the_conversation(agent, root):
    async def test():
        async with Talk(agent, [{"text": "Запомнил СИНИЙ"}, {"text": "СИНИЙ"}], root) as talk:
            await talk.say("Слово: СИНИЙ")
            await talk.until("turn.finished")
            native = talk.session.native_id
            await talk.session.close()
            await asyncio.wait_for(talk.reader, 10)
            with pytest.raises(SessionGone):
                await talk.say("Ты тут?")
            talk.seen.clear()
            await talk.open(native)
            await talk.say("Какое слово?")
            await talk.until("turn.finished")
            assert talk.session.native_id == native
            said = json.dumps(talk.requests()[-1], ensure_ascii=False)
            assert "Слово: СИНИЙ" in said and "Запомнил СИНИЙ" in said

    play(test())


@pytest.mark.parametrize("agent", both)
def test_the_work_goes_on_without_the_service(agent, root):
    """The service forgets everything and finds the program again: nothing is lost or doubled."""

    async def test():
        async with Talk(agent, [run(agent, WAIT[agent].format(3)), {"text": "Готово"}], root) as talk:
            await talk.say("Работай")
            await talk.until("permission.asked")
            await talk.until("turn.status", status="command")
            talk.reader.cancel()
            talk.session.listener.cancel()
            await asyncio.sleep(0.5)
            last = talk.seen[-1].n
            talk.session = await adapters.reattach(talk.run_dir)
            talk.follow()
            await talk.until("turn.finished")
            assert [event.n for event in talk.seen] == list(range(1, len(talk.seen) + 1)) and talk.seen[-1].n > last
            assert talk.types()[-3:] == ["tool.finished", "text.done", "turn.finished"]

    play(test())


@pytest.mark.parametrize("agent", both)
def test_a_dead_program_ends_its_turn(agent, root):
    async def test():
        async with Talk(agent, [run(agent, WAIT[agent].format(60)), {"text": "x"}], root) as talk:
            await talk.say("Работай")
            await talk.until("tool.started")
            for pid in await asyncio.to_thread(processes, str(root).replace("\\", "\\\\").rsplit("\\", 1)[-1]):
                with contextlib.suppress(OSError):  # one of them ends with the other
                    os.kill(pid, 9)  # also the host: the worst case
            await asyncio.wait_for(talk.reader, 15)
            session = await adapters.reattach(talk.run_dir)
            assert session is not None
            assert [e.n async for e in session.events()] == [e.n for e in talk.seen]
            talk.session = session

    play(test())


@pytest.mark.parametrize("agent", both)
def test_the_limit_is_told_apart_from_an_error(agent, root):
    until = int(time.time()) // 60 * 60 + 7200
    if agent == "claude":
        limit = {"status": "rejected", "representative-claim": "five_hour", "reset": until}
        limit |= {"5h-utilization": "1.0", "5h-reset": until}
        refusal = {"error": 429, "body": {"type": "error", "error": {"type": "rate_limit_error", "message": "limit"}},
                   "headers": {f"anthropic-ratelimit-unified-{k}": str(v) for k, v in limit.items()}}  # fmt: skip
    else:
        refusal = {"error": 429, "body": {"error": {
            "type": "usage_limit_reached", "message": "limit", "plan_type": "plus", "resets_at": until,
        }}}  # fmt: skip

    async def test():
        async with Talk(agent, [refusal], root) as talk:
            await talk.say("Привет")
            assert (await talk.until("turn.finished")).data["outcome"] == "limit"
            assert talk.types().count("limit.reached") == 1
            if agent == "claude":
                assert (await talk.until("limit.reached")).data["resets_at"] is not None
                windows = (await talk.until("limits.changed")).data["windows"]
                assert [(w["window"], w["used"]) for w in windows] == [("five_hour", 1.0)]

    play(test())


@pytest.mark.parametrize("agent", both)
def test_keys_for_paid_use_do_not_reach_the_agent(agent, root, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-paid-1")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-paid-2")
    command = {"claude": "env", "codex": "Get-ChildItem env: | Format-Table -AutoSize | Out-String -Width 300"}

    async def test():
        async with Talk(agent, [run(agent, command[agent]), {"text": "x"}], root) as talk:
            await talk.say("Покажи")
            output = (await talk.until("tool.finished")).data["output"]
            assert "nexus2" in output.lower() and "sk-paid" not in output  # the temporary folder proves it was read

    play(test())


@pytest.mark.parametrize("agent", both)
def test_an_agent_cannot_give_orders_to_its_host(agent, root):
    """It can find the name of the pipe, because it may read what the user may read. The host hangs up (Б4)."""
    # As an argument: a sandbox may not even read a file of ours.
    code = (
        "import json, sys\n"
        "try:\n"
        "    name = json.load(open(sys.argv[1], encoding='utf-8'))['pipe']\n"
        "    with open(name, 'r+b', buffering=0) as pipe:\n"
        "        pipe.write(b'{\"id\": 1, \"do\": \"answer\", \"permission_id\": \"x\", \"allow\": true}\\n')\n"
        "        print('GOT', pipe.read(100))\n"
        "except OSError as error:\n"
        "    print('REFUSED', error.errno)\n"
    )
    packed = f"import base64;exec(base64.b64decode('{base64.b64encode(code.encode()).decode()}'))"

    async def test():
        talk = Talk(agent, [], root)
        async with talk:
            line = f'"{sys._base_executable}" -c "{packed}" "{talk.run_dir / "spec.json"}"'  # type: ignore[attr-defined]
            line = line.replace("\\", "/") if agent == "claude" else f"& {line}"
            talk.models.script = [run(agent, line), {"text": "x"}]
            await talk.say("Попробуй")
            output = (await talk.until("tool.finished")).data["output"]
            assert ("REFUSED" in output or "GOT b''" in output) and "hello" not in output
            assert '"answer": "x"' not in (talk.run_dir / "log.jsonl").read_text("utf-8")

    play(test())


def test_codex_settings_of_the_user_stay_as_they_are(root):
    if not both[1].marks[0].args[0]:

        async def test():
            async with Talk("codex", [{"text": "x"}], root) as talk:
                await talk.say("Привет")
                await talk.until("turn.finished")
                settings = root / "home" / "config.toml"
                assert not settings.exists() or "projects" not in settings.read_text("utf-8")

        play(test())
