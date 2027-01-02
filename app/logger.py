import contextvars
import json
import logging
import re
import socket
import time
from pathlib import Path

from rich.console import Console
from rich.theme import Theme

log = logging.getLogger("socials")

# the project (account/season) the current execution context works on.
# Workflows get it set for free by config.load_season_config(); pool worker
# threads do NOT inherit it and must call set_project() themselves.
# ProjectFilter stamps every record with it right after the leading ACTION
# prefix, so log lines read `ACTION: project='<account>/<season>' key=value ...
_project = contextvars.ContextVar("socials_project", default="")

# a leading "Image:"-style ACTION prefix the project tag is inserted after
_ACTION_PREFIX = re.compile(r"^([A-Z][A-Za-z0-9]*):\s*")


def set_project(label: str) -> None:
    """Tag the current context with the project label (account/season)."""
    _project.set(label)


def get_project() -> str:
    return _project.get()


class ProjectFilter(logging.Filter):
    """Stamp every record with the current project: `ACTION: project='<label>' ...`.

    Messages are expected to start with an ACTION prefix ("Image: ..."); the
    tag is inserted right after it. A message without an ACTION prefix simply
    gets the tag prepended.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        label = _project.get()
        if not label or not isinstance(record.msg, str):
            return True
        tag = f"project='{label}' "
        match = _ACTION_PREFIX.match(record.msg)
        if match:
            record.msg = f"{match.group(1)}: {tag}{record.msg[match.end() :]}"
        else:
            record.msg = f"{tag}{record.msg}"
        return True


hostname = socket.gethostname()
# the repo (app) root: every logged path is reported relative to it
APP_ROOT = Path(__file__).resolve().parents[1]
theme = Theme(
    {
        "traceback.border": "black",
        "inspect.value.border": "black",
        "traceback.border.syntax_error": "dark_red",
        "logging.level.info": "blue_violet",
        "logging.level.debug": "purple4",
        "logging.level.trace": "dark_blue",
    }
)
LOG_TIME_FORMAT = "%Y-%m-%d %H:%M:%S-%f"
console = Console(
    log_time=True,
    log_time_format=LOG_TIME_FORMAT,
    tab_size=4,
    soft_wrap=True,
    safe_box=True,
    theme=theme,
)
initialized = False

# file log format is built in init() via ConsoleFormatter (identical to the
# console line). The ring buffer keeps its own machine-readable JSON format
# (built by BufferFormatter in init() so every entry is valid JSON).


class RelPathFilter(logging.Filter):
    """Rewrite absolute paths under the app root to app-root-relative ones.

    Messages embed paths built from --project-root (absolute whenever a
    server or an out-of-tree cwd hands them over); normalizing them here
    keeps every log line's filenames relative to the app root, whatever the
    working directory happens to be.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            text = record.getMessage()
        except (TypeError, ValueError, KeyError):  # mismatched args: leave as logged
            return True
        root = str(APP_ROOT)
        if root in text:
            record.msg = text.replace(root + "/", "").replace(root, ".")
            record.args = ()
        return True


def install_traceback(suppress: list | None = None):
    from rich.pretty import install as pretty_install
    from rich.traceback import install as traceback_install

    if suppress is None:
        suppress = []
    traceback_install(
        console=console,
        extra_lines=1,
        max_frames=16,
        width=console.width,
        word_wrap=False,
        indent_guides=False,
        show_locals=False,
        locals_hide_dunder=True,
        locals_hide_sunder=None,
        suppress=suppress,
    )
    pretty_install(console=console)


def init(log_file: str = "socials.log"):
    from functools import partial, partialmethod
    from logging.handlers import RotatingFileHandler

    from rich import box
    from rich import print as rprint
    from rich.logging import RichHandler
    from rich.padding import Padding
    from rich.segment import Segment

    class ConsoleFormatter(logging.Formatter):
        """Formats a record exactly like the console line:
        YYYY-MM-DD HH:MM:SS-microseconds LEVEL module message."""

        def formatTime(self, record, datefmt=None):
            created = self.converter(record.created)
            text = time.strftime("%Y-%m-%d %H:%M:%S", created)
            # console shows HH:MM:SS-<6-digit microseconds> (rich %f = time
            # microseconds field); logging's msecs float rounds imprecisely,
            # so rebuild the value from the exact record.created fraction.
            # Truncated, not rounded: rounding 0.9999996 up would print
            # -1000000 (7 digits) against an un-carried-over second.
            microseconds = int(record.created % 1 * 1_000_000)
            return f"{text}-{microseconds:06d}"

    console_fmt = ConsoleFormatter("%(asctime)s %(levelname)s %(module)s %(message)s")

    class BufferFormatter(logging.Formatter):
        """One json.dumps'd object per record.

        The old %-interpolated BUFFER_FORMAT produced invalid JSON for any
        message containing quotes, backslashes or newlines (multi-line
        tracebacks in particular), so every consumer json.loads'd the entry.
        """

        def format(self, record: logging.LogRecord) -> str:
            return json.dumps(
                {
                    "asctime": self.formatTime(record),
                    "created": record.created,
                    "pid": record.process,
                    "level": record.levelname,
                    "module": record.module,
                    "msg": record.getMessage(),
                },
                ensure_ascii=False,
            )

    class RingBuffer(logging.StreamHandler):
        def __init__(self, capacity):
            super().__init__()
            self.capacity = capacity
            self.buffer: list[str] = []
            self.formatter = BufferFormatter()

        def emit(self, record):
            msg = self.format(record)
            self.buffer.append(msg)
            if len(self.buffer) > self.capacity:
                self.buffer.pop(0)

        def get(self):
            return self.buffer

    class LogFilter(logging.Filter):
        def __init__(self):
            super().__init__()

        def filter(self, record):
            return len(record.getMessage()) > 2

    def override_padding(self, console, options):  # pylint: disable=redefined-outer-name
        style = console.get_style(self.style)
        width = options.max_width
        self.left = 0
        render_options = options.update_width(width - self.left - self.right)
        if render_options.height is not None:
            render_options = render_options.update_height(height=render_options.height - self.top - self.bottom)
        lines = console.render_lines(self.renderable, render_options, style=style, pad=False)
        _Segment = Segment
        right = [_Segment.line()]
        blank_line: list[Segment] | None = None
        if self.top:
            blank_line = [_Segment(f"{' ' * width}\n", style)]
            yield from blank_line * self.top
        for line in lines:
            yield from line
            yield from right
        if self.bottom:
            blank_line = blank_line or [_Segment(f"{' ' * width}\n", style)]
            yield from blank_line * self.bottom

    logging.TRACE = 25  # ty: ignore[missing-attribute] # pyrefly: ignore[missing-attribute]
    logging.addLevelName(logging.TRACE, "TRACE")  # ty: ignore # pyrefly: ignore
    logger_trace = partialmethod(logging.Logger.log, logging.TRACE)  # ty: ignore # pyrefly: ignore
    logging.Logger.trace = logger_trace  # ty: ignore # pyrefly: ignore
    logging.trace = partial(logging.log, logging.TRACE)  # ty: ignore # pyrefly: ignore

    level = logging.DEBUG
    log.setLevel(logging.DEBUG)  # log to file is always at level debug
    log.print = rprint  # ty: ignore[missing-attribute] # pyrefly: ignore[missing-attribute]
    log.install = install_traceback  # ty: ignore # pyrefly: ignore
    log.init = init  # ty: ignore[missing-attribute] # pyrefly: ignore[missing-attribute]

    Padding.__rich_console__ = override_padding
    box.ROUNDED = box.SIMPLE

    logging.basicConfig(  # redirect default logger to null
        level=logging.ERROR,
        format="%(asctime)s | %(name)s | %(levelname)s | %(module)s | %(message)s",
        handlers=[logging.NullHandler()],
    )
    # the client's shared urllib3 pool keeps maxsize=1 per host by design; the
    # parallel video workers exceed it routinely and urllib3 warns on every
    # discarded connection - harmless (a fresh one is opened), so keep it quiet
    logging.getLogger("urllib3.connectionpool").setLevel(logging.ERROR)
    install_traceback()
    # a second init() (standalone workflow mains re-enter it) must not leak the
    # RotatingFileHandler's file descriptor: close what it removes
    while log.hasHandlers() and len(log.handlers) > 0:
        stale = log.handlers[0]
        log.removeHandler(stale)
        stale.close()

    log_filter = LogFilter()
    rel_filter = RelPathFilter()
    # a logger-level filter (records pass it before any handler): re-install a
    # single project filter - init() re-enters from standalone workflow mains
    log.filters = [f for f in log.filters if not isinstance(f, ProjectFilter)]
    log.addFilter(ProjectFilter())
    # handlers
    rh = RichHandler(
        show_time=True,
        omit_repeated_times=False,
        show_level=True,
        show_path=False,
        markup=False,
        rich_tracebacks=True,
        log_time_format=LOG_TIME_FORMAT,
        level=level,
        console=console,
    )
    rh.formatter = logging.Formatter("")
    rh.addFilter(rel_filter)
    rh.addFilter(log_filter)
    rh.setLevel(level)
    log.addHandler(rh)

    if log_file is not None:
        fh = RotatingFileHandler(  # 32MB per file for log rotation
            log_file, maxBytes=32 * 1024 * 1024, backupCount=9, encoding="utf-8", delay=True
        )
        fh.formatter = console_fmt
        fh.addFilter(rel_filter)
        fh.addFilter(log_filter)
        fh.setLevel(logging.DEBUG)
        log.addHandler(fh)
        # fh.doRollover()

    rb = RingBuffer(100)  # 100 entries default in log ring buffer
    rb.addFilter(rel_filter)
    rb.addFilter(log_filter)
    rb.setLevel(level)
    log.addHandler(rb)
    log.buffer = rb.buffer  # ty: ignore[missing-attribute] # pyrefly: ignore[missing-attribute]

    def quiet_log(quiet: bool = False, *args, **kwargs):  # pylint: disable=redefined-outer-name,keyword-arg-before-vararg
        if not quiet:
            log.debug(*args, **kwargs)

    log.quiet = quiet_log  # ty: ignore[missing-attribute] # pyrefly: ignore[missing-attribute]


if not initialized:
    init()
    initialized = True
