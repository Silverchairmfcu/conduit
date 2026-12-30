"""Terminal output: colours when attached to a TTY, plain text otherwise."""
from __future__ import annotations

import sys
from typing import TextIO


class UI:
    def __init__(self, stream: TextIO | None = None, color: bool | None = None) -> None:
        self.stream = stream or sys.stdout
        self.tty = bool(getattr(self.stream, "isatty", lambda: False)())
        self.color = self.tty if color is None else color
        self._streaming = False

    # colours -----------------------------------------------------------------
    def _c(self, code: str, text: str) -> str:
        return f"\x1b[{code}m{text}\x1b[0m" if self.color else text

    def dim(self, text: str) -> str:
        return self._c("2", text)

    def bold(self, text: str) -> str:
        return self._c("1", text)

    def cyan(self, text: str) -> str:
        return self._c("36", text)

    def yellow(self, text: str) -> str:
        return self._c("33", text)

    def red(self, text: str) -> str:
        return self._c("31", text)

    def green(self, text: str) -> str:
        return self._c("32", text)

    # output ------------------------------------------------------------------
    def write(self, text: str, end: str = "\n") -> None:
        self.stream.write(text + end)
        self.stream.flush()

    def stream_text(self, delta: str) -> None:
        self._streaming = True
        self.stream.write(delta)
        self.stream.flush()

    def end_stream(self) -> None:
        if self._streaming:
            self.stream.write("\n")
            self.stream.flush()
            self._streaming = False

    def info(self, text: str) -> None:
        self.write(self.dim(text))

    def warn(self, text: str) -> None:
        self.write(self.yellow(text))

    def error(self, text: str) -> None:
        self.write(self.red(text), end="\n")

    def tool_call(self, summary: str) -> None:
        self.end_stream()
        self.write(self.cyan("● " + summary))

    def tool_result(self, text: str, ok: bool = True) -> None:
        first = text.splitlines()[0] if text else ""
        if len(text) > 400:
            lines = text.splitlines()
            preview = "\n".join(lines[:6]) + f"\n... ({len(lines)} lines)"
        else:
            preview = text
        colour = self.dim if ok else self.red
        for line in preview.splitlines() or [""]:
            self.write(colour("  " + line))

    # prompts -----------------------------------------------------------------
    def ask(self, prompt: str) -> str:
        """Read a line from stdin (empty string when there is no TTY)."""
        try:
            return input(prompt)
        except EOFError:
            return ""
