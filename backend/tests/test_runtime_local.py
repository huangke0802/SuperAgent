from __future__ import annotations

import asyncio
import signal
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from app.core.config import settings
from app.runtime.config import RuntimeConfig, runtime_config_from_settings
from app.runtime.contracts import EventType, FinalStatus, RunRequest, RunState
from app.runtime.environments.local import LocalPlugin
from app.runtime.errors import (
    CapabilityUnsupported,
    ConfigInvalid,
    ConsumerConflict,
    PluginUnavailable,
    RuntimeValidationError,
)
from app.runtime.manager import RuntimeManager
from app.runtime.registry import build_manager
from app.runtime.contracts import LaunchSpec, ProcessHandle, SelfCheck


def make_config(tmp_path: Path, **changes: object) -> RuntimeConfig:
    base = runtime_config_from_settings(settings)
    defaults: dict[str, object] = {
        "workspace_root": tmp_path,
        "timeout_seconds": 5.0,
        "stop_grace_seconds": 0.05,
        "force_grace_seconds": 0.05,
        "retention_seconds": 0.05,
        "reaper_interval_seconds": 0.05,
        "event_buffer_bytes": 1024,
        "output_limit_bytes": 256,
        "protocol_limit_bytes": 65536,
    }
    defaults.update(changes)
    config = replace(base, **defaults)  # type: ignore[arg-type]
    config.validate()
    return config


def workspace(config: RuntimeConfig, name: str = "ws") -> Path:
    path = config.workspace_root / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def request(
    config: RuntimeConfig,
    path: Path,
    *,
    scenario: str | None = None,
    **changes: object,
) -> RunRequest:
    values: dict[str, object] = {
        "goal": "分析会员提醒规则",
        "workspace": path,
        "adapter": "mock",
        "environment": "local",
        "timeout_seconds": 2.0,
        "request_id": "test-request-id",
    }
    values.update(changes)
    return RunRequest(**values)  # type: ignore[arg-type]


async def collect(handle) -> list:
    return [event async for event in handle.events()]


class FailingPlugin(LocalPlugin):
    async def start(self, spec: LaunchSpec, run_id: str) -> ProcessHandle:
        raise OSError("simulated launch failure")

    def self_check(self) -> SelfCheck:
        return SelfCheck(
            name="local",
            registered=True,
            available=True,
            config_valid=True,
            external_dependency="none",
            detail="test plugin",
        )


class GatedPlugin(LocalPlugin):
    def __init__(self, config: RuntimeConfig) -> None:
        super().__init__(config)
        self.started = asyncio.Event()
        self.gate = asyncio.Event()

    async def start(self, spec: LaunchSpec, run_id: str) -> ProcessHandle:
        handle = await super().start(spec, run_id)
        handle.metadata["gate"] = self.gate
        self.started.set()
        return handle

    async def stream(self, handle: ProcessHandle):
        gate = handle.metadata.get("gate")
        if gate is not None:
            await gate.wait()
        async for item in super().stream(handle):
            yield item

    async def stop(self, handle, grace_seconds: float, force_grace_seconds: float) -> bool:
        self.gate.set()
        return await super().stop(handle, grace_seconds, force_grace_seconds)

    async def cleanup(self, handle: ProcessHandle) -> bool:
        self.gate.set()
        return await super().cleanup(handle)


class UnconfirmedPlugin(GatedPlugin):
    def __init__(self, config: RuntimeConfig) -> None:
        super().__init__(config)
        self.confirmed = False

    async def stop(self, handle, grace_seconds: float, force_grace_seconds: float) -> bool:
        await super().stop(handle, grace_seconds, force_grace_seconds)
        return self.confirmed

    async def cleanup(self, handle: ProcessHandle) -> bool:
        await super().cleanup(handle)
        return self.confirmed


class SlowStartPlugin(LocalPlugin):
    def __init__(self, config: RuntimeConfig) -> None:
        super().__init__(config)
        self.entered = asyncio.Event()

    async def start(self, spec: LaunchSpec, run_id: str) -> ProcessHandle:
        self.entered.set()
        await asyncio.sleep(0.05)
        return await super().start(spec, run_id)


class UnavailablePlugin(LocalPlugin):
    def self_check(self) -> SelfCheck:
        return SelfCheck(
            name="local",
            registered=True,
            available=False,
            config_valid=True,
            external_dependency="test",
            detail="simulated unavailable plugin",
        )


def test_local_mock_success_events_and_repeatable_wait(tmp_path: Path) -> None:
    async def scenario() -> None:
        config = make_config(tmp_path)
        manager = build_manager(config)
        handle = await manager.submit(request(config, workspace(config)))
        events = await collect(handle)
        result = await handle.wait()
        result_again = await handle.wait(timeout=1)

        assert result == result_again
        assert result.status == FinalStatus.SUCCEEDED
        assert result.exit_code == 0
        assert result.exit_info is None
        assert result.usage is not None and result.usage.source == "mock-test"
        assert result.session_ref is not None
        assert [event.sequence for event in events] == list(range(1, len(events) + 1))
        assert [event.type for event in events].count(EventType.FINISHED) == 1
        assert events[0].type == EventType.STARTED
        assert events[-1].type == EventType.FINISHED
        assert any(
            event.type == EventType.OUTPUT and "会员提醒规则" in (event.text or "")
            for event in events
        )
        assert handle.state == RunState.SUCCEEDED
        handle.release()
        with pytest.raises(RuntimeValidationError):
            await handle.wait()
        assert (await manager.close())["stopped_runs"] == 0

    asyncio.run(scenario())


def test_single_consumer_and_consumer_exit_does_not_cancel(tmp_path: Path) -> None:
    async def scenario() -> None:
        config = make_config(tmp_path, mock_scenario="slow")
        manager = build_manager(config)
        handle = await manager.submit(request(config, workspace(config)))

        hold = asyncio.Event()

        async def first_event() -> None:
            async for event in handle.events():
                assert event.type == EventType.STARTED
                await hold.wait()
                break

        consumer = asyncio.create_task(first_event())
        await asyncio.sleep(0.02)
        with pytest.raises(ConsumerConflict):
            await collect(handle)
        hold.set()
        await consumer
        result = await handle.wait(timeout=2)
        assert result.status == FinalStatus.SUCCEEDED
        assert (await collect(handle))[-1].type == EventType.FINISHED
        handle.release()
        await manager.close()

    asyncio.run(scenario())


def test_stderr_is_output_not_success_result(tmp_path: Path) -> None:
    async def scenario() -> None:
        config = make_config(tmp_path, mock_scenario="stderr")
        manager = build_manager(config)
        handle = await manager.submit(request(config, workspace(config)))
        events = await collect(handle)
        stderr = [
            event
            for event in events
            if event.type == EventType.OUTPUT and event.stream == "stderr"
        ]
        assert stderr
        assert (await handle.wait()).status == FinalStatus.SUCCEEDED
        handle.release()
        await manager.close()

    asyncio.run(scenario())


def test_nonzero_exit_is_failed(tmp_path: Path) -> None:
    async def scenario() -> None:
        config = make_config(tmp_path, mock_scenario="nonzero")
        manager = build_manager(config)
        handle = await manager.submit(request(config, workspace(config)))
        events = await collect(handle)
        result = await handle.wait()
        assert result.status == FinalStatus.FAILED
        assert result.error_category == "exit_code"
        assert result.exit_code == 3
        assert sum(1 for e in events if e.type == EventType.FINISHED) == 1
        handle.release()
        await manager.close()

    asyncio.run(scenario())


def test_launch_failure_is_reported_through_events(tmp_path: Path) -> None:
    async def scenario() -> None:
        config = make_config(tmp_path)
        manager = RuntimeManager(
            config,
            {"mock": _mock_factory()},
            {"local": FailingPlugin},
        )
        handle = await manager.submit(request(config, workspace(config)))
        events = await collect(handle)
        result = await handle.wait()
        assert result.status == FinalStatus.FAILED
        assert result.error_category == "start_failed"
        assert not any(event.type == EventType.STARTED for event in events)
        assert sum(1 for e in events if e.type == EventType.FINISHED) == 1
        await manager.close()

    asyncio.run(scenario())


def _mock_factory():
    from app.runtime.adapters.mock import MockAdapter

    return MockAdapter


def test_buffered_output_bounded_without_consumer(tmp_path: Path) -> None:
    async def scenario() -> None:
        config = make_config(
            tmp_path,
            mock_scenario="large",
            output_limit_bytes=64,
            event_buffer_bytes=256,
            protocol_limit_bytes=1024 * 1024,
        )
        manager = build_manager(config)
        handle = await manager.submit(request(config, workspace(config)))
        result = await handle.wait(timeout=3)
        assert result.status == FinalStatus.SUCCEEDED
        events = await collect(handle)
        outputs = [e for e in events if e.type == EventType.OUTPUT]
        assert all(len((e.text or "").encode("utf-8")) <= 128 for e in outputs)
        assert sum(len((e.text or "").encode("utf-8")) for e in outputs) <= 512
        assert any(
            e.error_category == "display_truncated"
            for e in events
            if e.type == EventType.ERROR
        )
        assert events[-1].type == EventType.FINISHED
        handle.release()
        await manager.close()

    asyncio.run(scenario())


def test_dropped_display_events_keep_delivered_sequence_contiguous(tmp_path: Path) -> None:
    async def scenario() -> None:
        config = make_config(
            tmp_path,
            mock_scenario="flood",
            output_limit_bytes=256,
            event_buffer_bytes=512,
        )
        manager = build_manager(config)
        handle = await manager.submit(request(config, workspace(config)))
        result = await handle.wait(timeout=5)
        assert result.status == FinalStatus.SUCCEEDED
        events = await collect(handle)
        assert [event.sequence for event in events] == list(range(1, len(events) + 1))
        outputs = [event for event in events if event.type == EventType.OUTPUT]
        assert len(outputs) < 200
        assert any("输出 000" in (event.text or "") for event in outputs)
        assert not any("输出 199" in (event.text or "") for event in outputs)
        assert any(
            event.error_category == "display_truncated"
            for event in events
            if event.type == EventType.ERROR
        )
        assert events[-1].type == EventType.FINISHED
        handle.release()
        await manager.close()

    asyncio.run(scenario())


def test_local_session_resume_and_missing_session(tmp_path: Path) -> None:
    async def scenario() -> None:
        config = make_config(tmp_path)
        manager = build_manager(config)
        first = workspace(config, "first")
        request_one = request(config, first)
        first_handle = await manager.submit(request_one)
        first_result = await first_handle.wait(timeout=2)
        assert first_result.status == FinalStatus.SUCCEEDED
        assert first_result.session_ref
        first_handle.release()

        second = workspace(config, "second")
        second_handle = await manager.submit(
            request(config, second, session_ref=first_result.session_ref)
        )
        second_result = await second_handle.wait(timeout=2)
        assert second_result.status == FinalStatus.FAILED
        assert second_result.error_category == "session_not_found"
        second_handle.release()
        await manager.close()

    asyncio.run(scenario())


def test_docker_session_resume_is_rejected_before_handle(tmp_path: Path) -> None:
    async def scenario() -> None:
        config = make_config(tmp_path)
        manager = build_manager(config)
        with pytest.raises(CapabilityUnsupported):
            await manager.submit(
                request(
                    config,
                    workspace(config),
                    environment="docker",
                    session_ref="mock-session-1",
                )
            )
        await manager.close()

    asyncio.run(scenario())


def test_cancel_after_start_returns_cancelled(tmp_path: Path) -> None:
    async def scenario() -> None:
        config = make_config(tmp_path, mock_scenario="cancel")
        manager = build_manager(config)
        handle = await manager.submit(request(config, workspace(config), timeout_seconds=3))
        await _wait_for_event(handle, EventType.OUTPUT)
        assert await handle.cancel() is True
        result = await handle.wait(timeout=2)
        events = await collect(handle)
        assert result.status == FinalStatus.CANCELLED
        assert result.cleanup_confirmed is True
        assert sum(1 for e in events if e.type == EventType.FINISHED) == 1
        assert await handle.cancel() is False
        handle.release()
        await manager.close()

    asyncio.run(scenario())


async def _wait_for_event(handle, event_type: EventType) -> None:
    async for event in handle.events():
        if event.type == event_type:
            return


def test_cancel_during_start_stops_immediately(tmp_path: Path) -> None:
    async def scenario() -> None:
        config = make_config(tmp_path)
        plugin = SlowStartPlugin(config)
        manager = RuntimeManager(config, {"mock": _mock_factory()}, {"local": lambda _: plugin})
        handle = await manager.submit(request(config, workspace(config)))
        await asyncio.wait_for(plugin.entered.wait(), timeout=1)
        assert await handle.cancel() is True
        result = await handle.wait(timeout=3)
        assert result.status == FinalStatus.CANCELLED
        assert result.cleanup_confirmed is True
        await manager.close()

    asyncio.run(scenario())


def test_timeout_stops_process(tmp_path: Path) -> None:
    async def scenario() -> None:
        config = make_config(tmp_path, mock_scenario="timeout")
        manager = build_manager(config)
        handle = await manager.submit(request(config, workspace(config), timeout_seconds=0.2))
        result = await handle.wait(timeout=3)
        assert result.status == FinalStatus.TIMED_OUT
        assert result.error_category == "timeout"
        assert result.cleanup_confirmed is True
        handle.release()
        await manager.close()

    asyncio.run(scenario())


def test_cleanup_unconfirmed_is_failed_with_resource_id(tmp_path: Path) -> None:
    async def scenario() -> None:
        config = make_config(tmp_path)
        plugin = UnconfirmedPlugin(config)
        manager = RuntimeManager(
            config,
            {"mock": _mock_factory()},
            {"local": lambda _: plugin},
        )
        handle = await manager.submit(request(config, workspace(config)))
        await asyncio.wait_for(plugin.started.wait(), timeout=1)
        await handle.cancel()
        plugin.gate.set()
        result = await handle.wait(timeout=3)
        assert result.status == FinalStatus.FAILED
        assert result.error_category == "cleanup_unconfirmed"
        assert result.resource_id
        assert result.cleanup_confirmed is False
        assert result.exit_info == "cleanup_unconfirmed"
        with pytest.raises(RuntimeValidationError):
            handle.release()

        plugin.confirmed = True
        assert await handle.retry_cleanup() is True
        assert handle._result is not None
        assert handle._result.cleanup_confirmed is True
        handle.release()

    asyncio.run(scenario())


def test_close_reports_still_unconfirmed_resources(tmp_path: Path) -> None:
    async def scenario() -> None:
        config = make_config(tmp_path)
        plugin = UnconfirmedPlugin(config)
        manager = RuntimeManager(
            config,
            {"mock": _mock_factory()},
            {"local": lambda _: plugin},
        )
        handle = await manager.submit(request(config, workspace(config)))
        await asyncio.wait_for(plugin.started.wait(), timeout=1)
        await handle.cancel()
        plugin.gate.set()
        result = await handle.wait(timeout=3)
        report = await manager.close()
        assert result.resource_id is not None
        assert result.resource_id in report["unconfirmed_resources"]

    asyncio.run(scenario())


def test_natural_finish_and_cancel_race_has_one_final_event(tmp_path: Path) -> None:
    async def scenario() -> None:
        config = make_config(tmp_path)
        manager = build_manager(config)
        handle = await manager.submit(request(config, workspace(config)))
        await handle.cancel()
        events = await collect(handle)
        result = await handle.wait(timeout=2)
        assert result.status in {FinalStatus.SUCCEEDED, FinalStatus.CANCELLED}
        assert sum(1 for e in events if e.type == EventType.FINISHED) == 1
        handle.release()
        await manager.close()

    asyncio.run(scenario())


def test_local_force_stop_uses_process_group(tmp_path: Path) -> None:
    async def scenario() -> None:
        config = make_config(tmp_path)
        plugin = LocalPlugin(config)
        spec = LaunchSpec(
            cli_id="test",
            program=sys.executable,
            args=(
                "-c",
                "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                "print('ready', flush=True); time.sleep(30)",
            ),
            stdin="",
            workspace=workspace(config),
            env={"PYTHONUNBUFFERED": "1"},
            timeout_seconds=3,
            permission_policy={"source": "test"},
        )
        handle = await plugin.start(spec, "force-stop-test")
        await asyncio.sleep(0.1)
        stopped = await plugin.stop(handle, 0.05, 0.05)
        assert stopped is True
        assert handle.raw.returncode == -signal.SIGKILL
        assert await plugin.cleanup(handle) is True

    asyncio.run(scenario())


def test_validation_rejects_bad_paths_plugins_and_config(tmp_path: Path) -> None:
    async def scenario() -> None:
        config = make_config(tmp_path)
        manager = build_manager(config)
        with pytest.raises(RuntimeValidationError):
            await manager.submit(request(config, tmp_path.parent))
        with pytest.raises(RuntimeValidationError):
            await manager.submit(request(config, workspace(config), goal="  "))
        with pytest.raises(CapabilityUnsupported):
            await manager.submit(request(config, workspace(config), adapter="unknown"))
        with pytest.raises(PluginUnavailable):
            unavailable = RuntimeManager(
                config,
                {"mock": _mock_factory()},
                {"local": UnavailablePlugin},
            )
            await unavailable.submit(request(config, workspace(config)))
            await unavailable.close()
        with pytest.raises(ConfigInvalid):
            make_config(tmp_path, event_buffer_bytes=8, output_limit_bytes=64)
        await manager.close()

    asyncio.run(scenario())
