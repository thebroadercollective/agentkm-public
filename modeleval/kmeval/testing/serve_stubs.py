"""Run the stub candidate endpoint and the stub judge as one foreground process (end-to-end checks on a box
with no model): ``python -m kmeval.testing.serve_stubs --llm-port 9101 --judge-port 9102 [--pid-file F]``.

Both bind 127.0.0.1. The candidate stub answers every production step deterministically
(:class:`kmeval.testing.stub_llm.StubServer`); the judge stub answers the rubric schemas by rule
(:class:`kmeval.testing.stub_judge.StubJudge`). Stops on SIGTERM / SIGINT.
"""

from __future__ import annotations

import argparse
import os
import signal
import sys
import threading
from pathlib import Path

from kmeval.testing.stub_judge import StubJudge
from kmeval.testing.stub_llm import StubServer


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m kmeval.testing.serve_stubs")
    ap.add_argument("--llm-port", type=int, required=True)
    ap.add_argument("--judge-port", type=int, required=True)
    ap.add_argument("--root", default="Stub/Model-1B")
    ap.add_argument("--max-model-len", type=int, default=65535)
    ap.add_argument("--pid-file", type=Path)
    a = ap.parse_args(argv)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    llm = StubServer(root=a.root, max_model_len=a.max_model_len, port=a.llm_port)
    judge = StubJudge(port=a.judge_port)
    print(f"stub llm {llm.start()}  stub judge {judge.start()}", flush=True)
    if a.pid_file:
        a.pid_file.write_text(f"{os.getpid()}\n", encoding="utf-8")
    try:
        stop.wait()
    finally:
        llm.stop()
        judge.stop()
        print(f"stopped: {len(llm.requests)} candidate requests, {judge.posts} judge posts", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
