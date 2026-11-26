from __future__ import annotations

import asyncio
import json

from app.chat.events import HEARTBEAT, EventChannel, encode_frame
from app.chat.usage import Usage, UsageTotal, aggregate_usage


def test_sse_frames_are_well_formed_and_end_with_a_blank_line() -> None:
    frame = encode_frame("output", {"type": "output", "data": {"text": "学\n习"}})
    assert frame.startswith("event: output\ndata: ")
    assert frame.endswith("\n\n")
    head, _, data = frame.rstrip("\n").partition("\n")
    assert head == "event: output"
    assert "\n" not in data[len("data: "):]  # one data line: JSON escapes newlines
    assert json.loads(data[len("data: "):])["data"]["text"] == "学\n习"
    assert HEARTBEAT == ": keep-alive\n\n"


def test_channel_drops_a_slow_subscriber_instead_of_blocking_the_writer() -> None:
    async def scenario() -> tuple[int, list[str], bool]:
        channel = EventChannel(max_events=2, max_bytes=4096)
        base = {"session_id": "s", "run_id": "r"}
        # Published before anyone subscribes: queued, bounded.
        assert channel.publish("accepted", {"n": 1}, base)
        assert channel.publish("started", {"n": 2}, base)
        assert not channel.publish("output", {"n": 3}, base)  # queue full
        frames = [frame async for frame in channel.stream(1.0)]
        return channel.sequence, frames, channel.overflowed

    sequence, frames, overflowed = asyncio.run(scenario())
    assert sequence == 3
    assert overflowed
    assert [json.loads(frame.split("data: ", 1)[1])["sequence"] for frame in frames] == [1, 2]

    async def gone() -> bool:
        channel = EventChannel(max_events=2, max_bytes=64)
        stream = channel.stream(1.0)
        assert await stream.__anext__() is not None or True
        await stream.aclose()  # the browser left
        return channel.publish("output", {}, {"session_id": "s", "run_id": "r"})

    assert not asyncio.run(gone())


def test_heartbeat_is_a_comment_frame() -> None:
    async def scenario() -> list[str]:
        channel = EventChannel(max_events=2, max_bytes=4096)
        frames = []
        async for frame in channel.stream(0.05):
            frames.append(frame)
            if len(frames) == 2:
                channel.finish()
        return frames

    assert asyncio.run(scenario()) == [HEARTBEAT, HEARTBEAT]


def test_usage_cumulative_reports_are_not_added() -> None:
    reports = [
        Usage(input_tokens=1000, output_tokens=100, source="mock-test", cumulative=True),
        Usage(input_tokens=1300, output_tokens=220, source="mock-test", cumulative=True),
    ]
    final = Usage(input_tokens=1300, output_tokens=220, source="mock-test", cumulative=True)
    total = aggregate_usage(reports, final)
    assert (total.input_tokens, total.output_tokens) == (1300, 220)
    assert total.aggregation == "cumulative" and total.cache_read_tokens is None
    assert total.cost is None and total.currency is None


def test_usage_delta_reports_are_summed() -> None:
    reports = [
        Usage(input_tokens=100, output_tokens=10, cost_usd=0.01, source="test-delta"),
        Usage(input_tokens=50, output_tokens=5, cost_usd=0.02, source="test-delta"),
    ]
    total = aggregate_usage(reports, None)
    assert (total.input_tokens, total.output_tokens) == (150, 15)
    assert total.cost is not None and abs(total.cost - 0.03) < 1e-9
    assert total.aggregation == "delta" and total.currency == "USD"


def test_usage_missing_or_ambiguous_values_stay_unknown() -> None:
    assert aggregate_usage([], None).aggregation == "unknown"
    assert not UsageTotal(aggregation="unknown").reported
    partial = [Usage(input_tokens=10, output_tokens=None)]
    assert aggregate_usage(partial, None).output_tokens is None
    mixed = [
        Usage(input_tokens=10, cumulative=True),
        Usage(input_tokens=5),
    ]
    total = aggregate_usage(mixed, None)
    assert total.aggregation == "unknown" and total.input_tokens is None


def test_estimated_cost_keeps_its_source() -> None:
    final = Usage(
        input_tokens=10, output_tokens=5, cost_usd=0.5, source="claude:result", cumulative=True
    )
    total = aggregate_usage([], final)
    assert total.is_estimated and total.currency == "USD"
    assert total.cost_source == "claude:result" and total.price_source == "claude:result"
