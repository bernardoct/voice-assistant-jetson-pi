#!/usr/bin/env python3
"""Wyoming speech-to-text server backed by NVIDIA Parakeet TDT via onnx-asr.

Home Assistant's Wyoming integration connects to this and sends one utterance
per connection; the transcript goes back as a single event.
"""

import argparse
import asyncio
import ctypes
import logging
import time
from functools import partial

import numpy as np
import onnx_asr
import onnxruntime as ort
from wyoming.asr import Transcript
from wyoming.audio import AudioChunk, AudioChunkConverter, AudioStart, AudioStop
from wyoming.event import Event
from wyoming.info import AsrModel, AsrProgram, Attribution, Describe, Info
from wyoming.server import AsyncEventHandler, AsyncServer

_LOGGER = logging.getLogger("stt")

SAMPLE_RATE = 16000
# Anything shorter than this is a mis-trigger, not speech.
MIN_SAMPLES = SAMPLE_RATE // 5


def release_memory() -> None:
    """Give freed memory back to the system (glibc only; elsewhere a no-op).

    Loading leaves about 470 MB that has been freed but that glibc holds on to.
    """
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):
        pass


def load_model(name: str, device: str, threads: int):
    options = ort.SessionOptions()
    options.log_severity_level = 3
    # The arena keeps peak allocations forever; on a board where the LLM takes
    # most of the RAM, give that memory back between utterances.
    options.enable_cpu_mem_arena = False
    if threads:
        options.intra_op_num_threads = threads
    if device == "cuda":
        # Full-precision weights: the int8 graph falls back to CPU kernels on CUDA.
        providers = [
            ("CUDAExecutionProvider", {"cudnn_conv_algo_search": "HEURISTIC"}),
            "CPUExecutionProvider",
        ]
        return onnx_asr.load_model(name, providers=providers, sess_options=options)
    return onnx_asr.load_model(
        name,
        quantization="int8",
        providers=["CPUExecutionProvider"],
        sess_options=options,
    )


class SttHandler(AsyncEventHandler):
    def __init__(self, info: Info, model, lock: asyncio.Lock, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._info_event = info.event()
        self._model = model
        self._lock = lock
        self._converter = AudioChunkConverter(rate=SAMPLE_RATE, width=2, channels=1)
        self._audio = bytearray()

    async def handle_event(self, event: Event) -> bool:
        if Describe.is_type(event.type):
            await self.write_event(self._info_event)
            return True

        if AudioStart.is_type(event.type):
            self._audio.clear()
            return True

        if AudioChunk.is_type(event.type):
            chunk = self._converter.convert(AudioChunk.from_event(event))
            self._audio.extend(chunk.audio)
            return True

        if AudioStop.is_type(event.type):
            samples = np.frombuffer(bytes(self._audio), dtype=np.int16)
            self._audio.clear()
            text = ""
            if len(samples) >= MIN_SAMPLES:
                audio = samples.astype(np.float32) / 32768.0
                start = time.monotonic()
                async with self._lock:
                    text = await asyncio.get_running_loop().run_in_executor(
                        None, partial(self._model.recognize, audio, sample_rate=SAMPLE_RATE)
                    )
                _LOGGER.info(
                    "%.1fs audio -> %d ms: %r",
                    len(samples) / SAMPLE_RATE,
                    (time.monotonic() - start) * 1000,
                    text,
                )
            await self.write_event(Transcript(text=text).event())
            # After the reply, so it adds nothing to the response time.
            await asyncio.get_running_loop().run_in_executor(None, release_memory)
            return False

        return True


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uri", default="tcp://0.0.0.0:10300")
    parser.add_argument("--model", default="nemo-parakeet-tdt-0.6b-v2")
    parser.add_argument("--device", choices=["cpu", "cuda"], default="cpu")
    parser.add_argument("--threads", type=int, default=0, help="0 = all cores")
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )

    start = time.monotonic()
    model = load_model(args.model, args.device, args.threads)
    # First inference is slow (graph warm-up); pay for it before anyone speaks.
    model.recognize(np.zeros(SAMPLE_RATE, dtype=np.float32), sample_rate=SAMPLE_RATE)
    release_memory()
    _LOGGER.info("Loaded %s on %s in %.1fs", args.model, args.device, time.monotonic() - start)

    attribution = Attribution(name="NVIDIA", url="https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2")
    info = Info(
        asr=[
            AsrProgram(
                name="parakeet",
                description="NVIDIA Parakeet TDT on Jetson",
                attribution=attribution,
                installed=True,
                version="1.0",
                models=[
                    AsrModel(
                        name=args.model,
                        description=args.model,
                        attribution=attribution,
                        installed=True,
                        languages=["en"],
                        version="1.0",
                    )
                ],
            )
        ]
    )

    server = AsyncServer.from_uri(args.uri)
    _LOGGER.info("Listening on %s", args.uri)
    await server.run(partial(SttHandler, info, model, asyncio.Lock()))


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
