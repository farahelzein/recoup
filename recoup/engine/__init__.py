"""Starts Omega, which runs the investigator, and answers its tool calls.

Omega is a Node library. Node itself comes from pip (`nodejs-wheel`), and Omega is installed next to this file the first
time it is needed, so there is nothing to set up by hand.
"""
from __future__ import annotations

import json
import os
import subprocess
from contextlib import suppress
from pathlib import Path
from typing import Callable

import nodejs_wheel

HERE = Path(__file__).parent


class EngineStopped(RuntimeError):
    """The engine ended before the agent did. Everything up to its last tool turn is saved."""

    def __init__(self, text: str = "The agent's process ended unexpectedly.", crashed: bool = True):
        super().__init__(text)
        self.crashed = crashed


def install() -> None:
    if (HERE / "node_modules" / "@future-agi" / "omega-core" / "package.json").exists():
        return
    print("Installing Omega (once, about half a minute) ...", flush=True)
    done = nodejs_wheel.npm(["ci", "--ignore-scripts", "--no-audit", "--no-fund"], return_completed_process=True, cwd=HERE,
                            capture_output=True, text=True, encoding="utf-8", errors="replace")
    if done.returncode:
        raise RuntimeError(f"Omega could not be installed: {done.stderr.strip()[-400:]}")


def warm() -> None:
    """Load Omega once and leave. The first load can take half a minute on Windows, and this way nobody has to watch it."""
    quiet = subprocess.DEVNULL
    subprocess.run([node(), "run.mjs"], cwd=HERE, stdin=quiet, stdout=quiet, stderr=quiet)


def node() -> str:
    root = Path(nodejs_wheel.__file__).parent
    return str(root / "node.exe" if os.name == "nt" else root / "bin" / "node")


class Engine:
    """One Omega process, working on one check."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.process: subprocess.Popen | None = None
        self.stopped = False

    def run(self, job: dict, on_tool: Callable[[dict], str], on_model: Callable[[dict], None],
            finished: Callable[[], bool]) -> None:
        """Run the agent, or carry on with it, until it is finished or has nothing more to say."""
        install()
        env = os.environ | {"OMEGA_HOME": str(self.folder.resolve()), "OMEGA_STORE_ENCRYPTION": "off", "NODE_NO_WARNINGS": "1"}
        with (self.folder / "engine.log").open("a", encoding="utf-8") as log:
            self.process = subprocess.Popen([node(), "run.mjs"], cwd=HERE, env=env, stdin=subprocess.PIPE,
                                            stdout=subprocess.PIPE, stderr=log, text=True, encoding="utf-8")
            try:
                if self.stopped:
                    raise EngineStopped
                self._send({"job": job | {"store": str((self.folder / "omega.json").resolve())}})
                for line in self.process.stdout:
                    if not line.startswith('{"'):  # a stray print from a library
                        continue
                    kind, body = next(iter(json.loads(line).items()))
                    if kind == "model":
                        on_model(body)
                    elif kind == "tool":
                        text = on_tool(body)
                        if finished():  # a closing remark from the model would only cost time and money
                            return
                        self._send({"id": body["id"], "text": text})
                    elif kind == "failed":
                        raise EngineStopped(body, crashed=False)
                    elif kind == "end":
                        if body["status"] == "failed":
                            raise EngineStopped(body["error"], crashed=False)
                        return
                raise EngineStopped
            finally:
                self.process.kill()
                self.process.wait()
                with suppress(OSError):  # an answer it never took is still waiting in the pipe
                    self.process.stdin.close()
                self.process.stdout.close()

    def stop(self) -> None:
        """Stop at once, the hard way. There is no softer path, so every stop proves that picking up again works."""
        self.stopped = True
        if self.process:
            self.process.kill()

    def _send(self, message: dict) -> None:
        try:
            self.process.stdin.write(json.dumps(message) + "\n")
            self.process.stdin.flush()
        except OSError:
            raise EngineStopped from None
