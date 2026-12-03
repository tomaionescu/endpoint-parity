"""Time the stream checker on recorded real streams, scaled to 10,000 chunks.

    uv run python tools/bench_stream.py
"""

import statistics
import time
from pathlib import Path

from endpoint_parity import sse, zoo

TRANSCRIPTS = Path(__file__).resolve().parent.parent / "zoo" / "transcripts"

for directory in sorted(TRANSCRIPTS.iterdir()):
    streams = [zoo.load_transcript(directory, path.stem)["stream"] for path in sorted(directory.glob("*.json"))]
    chunks = sum(event.strip() != "[DONE]" for raw in streams for event in sse.data_events(raw))
    rounds = 10_000 // chunks + 1
    times = []
    for _ in range(7):
        started = time.perf_counter()
        for _ in range(rounds):
            for raw in streams:
                sse.reassemble(raw)
        times.append(time.perf_counter() - started)
    scale = 1000 * 10_000 / (chunks * rounds)  # seconds for one run to ms per 10,000 chunks
    print(f"{directory.name}: {len(streams)} streams, {chunks} chunks, {sum(map(len, streams))} bytes; "
          f"{statistics.median(times) * scale:.1f} ms per 10,000 chunks (median of 7 runs of {chunks * rounds} chunks, "
          f"fastest {min(times) * scale:.1f}, slowest {max(times) * scale:.1f})")
