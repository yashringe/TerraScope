"""The assistant on the real services: conversations, their calculations, limits and crashes."""

import json
from collections.abc import Callable, Sequence
from datetime import date
from functools import partial
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
import sqlalchemy as sa
import typer
from fastapi.testclient import TestClient
from pydantic import SecretStr
from typer.testing import CliRunner

from terrascope.analytics.panel import Criteria
from terrascope.analytics.study import ChangeInputs
from terrascope.api.app import create_app
from terrascope.assistant.chat import Reply
from terrascope.assistant.facts import describe_result
from terrascope.assistant.state import Status
from terrascope.cli import _demo, _wait_for_reply, app
from terrascope.domain.errors import NotFoundError, RunConflictError, TransientProviderError
from terrascope.domain.periods import DatePeriod
from terrascope.services import assistant
from terrascope.services.assistant import AssistantService, Conversation
from terrascope.services.execution import recover_runs
from terrascope.services.system import System, assemble
from terrascope.storage.database import bind_storage
from terrascope.storage.files import FileStore
from tests.conftest import MODERN_RAIN, MODERN_TEMPERATURE, ArchiveBuilder, regime_row
from tests.integration.test_panel import AUTHORISED, DWD, KEY, FakeServers, rename_station, work
from tests.integration.test_study import make_archive

QUESTION = (
    "How did temperature and precipitation change in Germany between 2015 and 2020"
    " compared to the normal of 2011 to 2020?"
)
STATION_QUESTION = "What was the average temperature at station 00123 from 2016 to 2019?"
YEARS = DatePeriod(date(2011, 1, 1), date(2021, 1, 1))


class ScriptedModel:
    name = "scripted"

    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)

    def complete(self, instructions: str, content: str, shape: dict[str, Any]) -> Reply:  # noqa: ARG002
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return Reply(json.dumps(reply), 900, 100)


PROPOSAL = {
    "steps": [
        {
            "task": "statistics",
            "task_words": "average",
            "variables": [{"name": "temperature", "words": "temperature"}],
            "place_words": ["station 00123"],
            "period_words": "from 2016 to 2019",
        }
    ]
}


@pytest.fixture
def servers(build_archive: ArchiveBuilder) -> FakeServers:
    servers = FakeServers(build_archive)
    servers.archives = {
        name: rename_station(make_archive(build_archive, shift, YEARS), name)
        for name, shift in (("00123", 0.0), ("00456", 1.0), ("00789", -1.0))
    }
    return servers


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    """There is no second worker in these tests, so waiting cannot help."""
    monkeypatch.setattr(assistant, "LONGEST_WAIT", 0.0)


@pytest.fixture
def make_system(engine: sa.Engine, files: FileStore, servers: FakeServers) -> Callable[..., System]:
    def make(*replies: Any, **options: Any) -> System:
        model = ScriptedModel(*replies) if replies else None
        return assemble(engine, files, servers.client(), model, **options)

    return make


@pytest.fixture
def system(make_system: Callable[..., System]) -> System:
    return make_system()


@pytest.fixture
def empty_panel(system: System) -> UUID:
    """Selected stations whose data nobody has downloaded."""
    run_id = system.panel.submit(Criteria(size=16, start=YEARS.start, end=YEARS.end))
    assert work(system, run_id)["status"] == "succeeded"
    return run_id


@pytest.fixture
def panel_id(system: System, empty_panel: UUID) -> UUID:
    system.panel.ingest(empty_panel, DWD, YEARS, candidates=True)
    work_until_idle(system)
    return empty_panel


def unfinished(system: System) -> Sequence[UUID]:
    query = "SELECT id FROM run WHERE status IN ('queued', 'waiting') ORDER BY kind, created_at"
    with system.engine.connect() as connection:
        return list(connection.execute(sa.text(query)).scalars())


def work_until_idle(system: System) -> None:
    """Do what a worker does, calculations before conversations."""
    for _ in range(20):
        waiting = unfinished(system)
        if not waiting:
            return
        for run_id in waiting:
            work(system, run_id)
    raise AssertionError("the work does not end")


def talk(system: System, text: str, session_id: UUID | None = None) -> Conversation:
    session_id = system.assistant.ask(text, session_id)
    work_until_idle(system)
    return system.assistant.conversation(session_id)


def count(system: System, table: str) -> int:
    with system.engine.connect() as connection:
        return int(connection.execute(sa.text(f"SELECT count(*) FROM {table}")).scalar_one())  # noqa: S608


def test_the_answer_has_the_numbers_of_the_same_calculation_without_assistant(
    system: System, panel_id: UUID
) -> None:
    conversation = talk(system, QUESTION)
    assert conversation.status is Status.COMPLETED
    answer = conversation.state.answer
    assert answer is not None
    [step] = conversation.state.steps
    direct = ChangeInputs(
        operation="regional_change",
        panel_id=panel_id,
        start=date(2015, 1, 1),
        end=YEARS.end,
        reference_start=YEARS.start,
        reference_end=YEARS.end,
    )
    assert ChangeInputs.model_validate(step.inputs) == direct
    result = work(system, system.analysis.submit(direct))
    assert describe_result(step, result["result"]).lines == answer.results
    assert "says nothing about the climate" in " ".join(answer.limitations)
    assert any("Deutscher Wetterdienst" in source for source in answer.sources)
    assert answer.reports == [step.run_id]


@pytest.mark.usefixtures("panel_id")
def test_a_conversation_through_the_api(system: System) -> None:
    with TestClient(create_app(system, SecretStr(KEY))) as client:
        path = "/api/v1/assistant/sessions"
        body = {"message": "What was the average temperature at station 00123?"}
        created = client.post(path, json=body, headers=AUTHORISED)
        assert created.status_code == 202
        address = created.headers["location"]
        busy = client.post(f"{address}/messages", json={"message": "x"}, headers=AUTHORISED)
        assert busy.status_code == 409
        work_until_idle(system)
        waiting = client.get(address, headers=AUTHORISED).json()
        assert (waiting["status"], waiting["asks"]) == ("waiting", ["period"])
        client.post(f"{address}/messages", json={"message": "2016 to 2019"}, headers=AUTHORISED)
        work_until_idle(system)
        done = client.get(address, headers=AUTHORISED).json()
        assert done["status"] == "completed"
        [step] = done["steps"]
        assert client.get(f"/api/v1/runs/{step['run_id']}").json()["status"] == "succeeded"
        assert [m["role"] for m in done["messages"]] == ["user", "assistant"] * 2

        assert client.get(address).status_code == 401
        assert client.get(f"{path}/{uuid4()}", headers=AUTHORISED).status_code == 404
        for message in ("", "   ", "x" * 2001, "a\x00b", "\x1b[2J"):
            refused = client.post(path, json={"message": message}, headers=AUTHORISED)
            assert refused.status_code == 422, message
        lines = client.get("/metrics").text.splitlines()
        assert 'terrascope_conversations{status="completed"} 1.0' in lines


@pytest.mark.usefixtures("empty_panel")
def test_a_missing_station_is_downloaded_only_after_a_yes(
    system: System, servers: FakeServers
) -> None:
    before = len(servers.requests)
    conversation = talk(system, STATION_QUESTION)
    assert conversation.status is Status.WAITING
    assert "Shall I download it" in conversation.state.messages[-1].text
    assert len(servers.requests) == before
    conversation = talk(system, "yes", conversation.id)
    assert conversation.status is Status.COMPLETED, conversation.state.messages[-1].text
    assert len(servers.requests) > before


@pytest.mark.usefixtures("panel_id")
def test_a_lost_worker_does_not_repeat_a_calculation(
    system: System, monkeypatch: pytest.MonkeyPatch
) -> None:
    session_id = system.assistant.ask(STATION_QUESTION)
    before = count(system, "run")
    run_id = system.assistant.conversation(session_id).run_id
    save = AssistantService._save

    class WorkerLostError(BaseException):
        pass

    def lose(self: Any, attempt: Any, session: UUID, state: Any, reader: str) -> None:
        if any(step.run_id for step in state.steps):
            raise WorkerLostError
        save(self, attempt, session, state, reader)

    monkeypatch.setattr(AssistantService, "_save", lose)
    with pytest.raises(WorkerLostError):
        work(system, run_id)
    monkeypatch.setattr(AssistantService, "_save", save)
    assert count(system, "run") == before + 1
    with system.engine.begin() as connection:
        lost = "UPDATE procrastinate_jobs SET status = 'failed' WHERE args->>'run_id' = :id"
        connection.execute(sa.text(lost), {"id": str(run_id)})
    assert recover_runs(system.engine) == [run_id]
    work_until_idle(system)
    assert system.assistant.conversation(session_id).status is Status.COMPLETED
    assert count(system, "run") == before + 1


@pytest.mark.usefixtures("panel_id")
def test_waiting_for_a_calculation_frees_the_worker(system: System) -> None:
    session_id = system.assistant.ask(STATION_QUESTION)
    run_id = system.assistant.conversation(session_id).run_id
    paused = work(system, run_id)
    assert paused["status"] == "waiting"
    assert system.assistant.conversation(session_id).status is Status.EXECUTING
    work_until_idle(system)
    assert system.assistant.conversation(session_id).status is Status.COMPLETED


def test_a_cancelled_message_can_be_followed_by_another(system: System) -> None:
    session_id = system.assistant.ask("What can you do?")
    with pytest.raises(RunConflictError, match="still working"):
        system.assistant.ask("Hello?", session_id)
    with TestClient(create_app(system, SecretStr(KEY))) as client:
        run_id = system.assistant.conversation(session_id).run_id
        client.post(f"/api/v1/runs/{run_id}/cancellation", headers=AUTHORISED)
    conversation = system.assistant.conversation(session_id)
    assert conversation.status is Status.FAILED
    assert "not answered" in conversation.state.messages[-1].text
    assert talk(system, "Which data do you have?", session_id).status is Status.COMPLETED
    with pytest.raises(NotFoundError):
        system.assistant.conversation(uuid4())


@pytest.mark.usefixtures("panel_id")
def test_the_use_of_the_model_is_stored(make_system: Callable[..., System]) -> None:
    system = make_system(PROPOSAL, {"text": "It was {mean} on average, or 3 degrees."}, "x")
    conversation = talk(system, STATION_QUESTION)
    assert conversation.status is Status.COMPLETED
    assert conversation.tokens == 3000
    assert conversation.state.answer is not None
    assert conversation.state.answer.summary is None
    reading = system.statistics()
    assert reading.model_calls == {
        ("scripted", "read", True): (1, 900, 100),
        ("scripted", "summarise", False): (2, 1800, 200),
    }
    with system.engine.connect() as connection:
        turn = connection.execute(sa.text("SELECT * FROM assistant_turn")).mappings().one()
    assert turn["reader"].startswith("scripted, prompt ")
    assert turn["proposal"] == PROPOSAL
    assert turn["steps"][0]["run_id"]
    with TestClient(create_app(system, None)) as client:
        text = client.get("/metrics").text
    assert (
        'terrascope_model_tokens_total{direction="input",model="scripted",purpose="read"} 900.0'
        in text
    )
    assert STATION_QUESTION not in text


@pytest.mark.usefixtures("panel_id")
def test_the_daily_limit_holds_for_all_conversations(make_system: Callable[..., System]) -> None:
    system = make_system(PROPOSAL, PROPOSAL, daily_tokens=1000)
    first = talk(system, STATION_QUESTION)
    assert first.status is Status.COMPLETED
    assert first.state.answer is not None
    assert first.state.answer.summary is None
    second = talk(system, STATION_QUESTION)
    assert second.status is Status.FAILED
    assert "all its tokens for 24 hours" in second.state.messages[-1].text


def test_an_overloaded_model_is_asked_again_later(make_system: Callable[..., System]) -> None:
    unclear = {"steps": []}
    system = make_system(TransientProviderError("busy"), unclear)
    session_id = system.assistant.ask("Hello")
    run_id = system.assistant.conversation(session_id).run_id
    assert work(system, run_id)["status"] == "queued"
    assert work(system, run_id)["status"] == "succeeded"


# Command line


@pytest.fixture
def configured(
    system: System,
    files: FileStore,
    database_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TERRASCOPE_DATABASE_URL", database_url)
    monkeypatch.setenv("TERRASCOPE_STORAGE_DIR", str(files.root))
    bind_storage(system.engine, files)
    monkeypatch.setattr("terrascope.cli.time.sleep", lambda _: work_until_idle(system))


@pytest.mark.usefixtures("panel_id", "configured")
def test_a_conversation_on_the_command_line() -> None:
    runner = CliRunner()
    first = runner.invoke(app, ["ask", "What was the average temperature at station 00123?"])
    assert first.exit_code == 0, first.output
    assert "period" in first.output
    session = first.output.split()[-1]
    second = runner.invoke(app, ["ask", "from 2016 to 2019", "--session", session])
    assert "°C" in second.output
    assert "Run      " in second.output


@pytest.mark.usefixtures("configured")
def test_an_unreachable_model_is_named_on_the_command_line(
    make_system: Callable[..., System],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    system = make_system(*[TransientProviderError("the model is not running")] * 5)
    monkeypatch.setattr("terrascope.cli.time.sleep", lambda _: work_until_idle(system))
    conversation = _wait_for_reply(system, system.assistant.ask("Did it get warmer?"))
    assert conversation.status is Status.FAILED
    assert capsys.readouterr().err.count("the model is not running") >= 5


@pytest.mark.usefixtures("configured")
def test_the_evaluation_on_the_command_line() -> None:
    runner = CliRunner()
    result = runner.invoke(app, ["evaluate", "--rules", "--only", "one_operation_01"])
    assert result.exit_code == 0, result.output
    assert "1 scenarios" in result.output
    missing = runner.invoke(app, ["evaluate"])
    assert missing.exit_code == 1
    assert "no language model is configured" in missing.output


@pytest.fixture
def demo_system(system: System, monkeypatch: pytest.MonkeyPatch) -> System:
    """Use a synthetic station, and do the work whenever the demo waits for it."""
    monkeypatch.setattr("terrascope.cli.DEMO_STATION", "00123")
    monkeypatch.setattr("terrascope.cli.time.sleep", lambda _: work_until_idle(system))
    return system


def test_the_demo_shows_every_step(
    demo_system: System,
    servers: FakeServers,
    build_archive: ArchiveBuilder,
    capsys: pytest.CaptureFixture[str],
) -> None:
    days = DatePeriod(date(1991, 1, 1), date(2026, 1, 1))
    methods = {"RSK": MODERN_RAIN, "TMK": MODERN_TEMPERATURE}
    regimes = [regime_row(name, method, first="19910101") for name, method in methods.items()]
    build = partial(build_archive, regimes=regimes)
    servers.archives["00123"] = make_archive(build, 0.0, days)
    _demo(demo_system)
    shown = capsys.readouterr().out
    assert shown.count("$ terrascope") == 6
    assert "Same     yes" in shown
    assert "Statistics of temperature at 00123" in shown
    assert "The demo is finished" in shown


def test_the_demo_stops_at_the_first_problem(
    demo_system: System, servers: FakeServers, capsys: pytest.CaptureFixture[str]
) -> None:
    servers.failures["00123"] = httpx.Response(404)
    with pytest.raises(typer.Exit):
        _demo(demo_system)
    shown = capsys.readouterr().out
    assert "Error" in shown
    assert "\n2. " not in shown
