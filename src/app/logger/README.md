# logger

Structured JSON logging built on [structlog](https://www.structlog.org/).

## Table of Contents

- [Belongs here](#belongs-here)
- [Does not belong here](#does-not-belong-here)
- [Rule](#rule)
- [Hooks and bridges](#hooks-and-bridges)
- [One instance, but not a singleton](#one-instance-but-not-a-singleton)
- [Why no `structlog.configure()`](#why-no-structlogconfigure)
- [Output](#output)
- [UTF-8](#utf-8)
- [Output stream](#output-stream)
- [Levels](#levels)

## Belongs here

- `LogManager`, which hands out named child loggers via `get_child_logger(name)`.
- `ProcessIdentity`, the `env`, `app_name`, `instance`, and `app_version` stamped on
  every record. The caller builds it. `instance` and `app_version` fill themselves
  when omitted.
- The asyncio and `sys.excepthook` factories, `UvicornLogHandler` (rewrites
  `uvicorn.error` and `uvicorn.access` records as JSON), and `UvicornAsgiExceptionFilter`
  (kept so a handled HTTP 500 is not indexed twice).

Callers import `from app.logger import LogManager, ProcessIdentity`.

## Does not belong here

- `LoggerConfig`. Leaf modules still import it from `app.config`, not from this
  package's `__init__.py`.
- Choosing stdout. `LifecycleManager` passes `sys.stdout.buffer` when `logger_stream`
  is omitted. `LogManager` requires the stream and does not choose one.

## Rule

### Injected loggers

There is no global logger, and no module-level logger instance either. A component receives its
logger as a constructor argument:

```python
class UsersService:
    def __init__(self, logger: FilteringBoundLogger) -> None:
        self._logger = logger


# in the composition root
identity = ProcessIdentity(env=config.ENV, app_name=APP_NAME, app_version=app_version)
log_manager = LogManager(config.logger, identity, stream=sys.stdout.buffer)
users_service = UsersService(log_manager.get_child_logger("UsersService"))
```

### HTTP route loggers

If a custom HTTP route logs, it does not call `get_child_logger` itself. It calls
[`get_http_route_logger`](../http_routes/get_http_route_logger.py), which names the child
after `custom_route(..., name=)`. MCP tools and resources do not use it.

That `name=` is the Starlette route name. `get_http_route_logger` copies it into the
log `context` field. Set it explicitly so `context` stays stable when the handler
function is renamed.

```python
@mcp.custom_route("/readyz", methods=["GET"], name="k8s-probe-router.ready")
async def readiness_probe(request: Request) -> JSONResponse:
    get_http_route_logger(request).info("readiness.probe")
    ...
```

```json
{"context": "k8s-probe-router.ready", "level": "info", "ts": "2026-09-11T13:12:00.000000Z", "msg": "readiness.probe", "correlation_id": "6f1d3c2a-9b4e-4c11-8a2f-0e7b1d4a9c33", "env": "dev", "app": "fastmcp-polyrepo-template", "instance": "api-1", "app.version": "1.0.0"}
```

### correlation_id

`correlation_id` is bound by `CorrelationIdMiddleware` for the request, not by the route. The
processor chain already runs `structlog.contextvars.merge_contextvars` first, so every child
logger on that request — route, service, client — includes the same id. `env`, `app`,
`instance`, and `app.version` are stamped by `LogManager` on every record.

This is enforced by [.cursor/rules/logging.mdc](../../../.cursor/rules/logging.mdc).

## Hooks and bridges

`structlog.configure()` is not used as a global hook. Each surface closes over a
`LogManager` child from `wrap_logger()`. Grafana filters on `context`.

### Uncaught exceptions

- `make_unhandled_http_exception_handler` (`context="uvicorn"`) — Starlette `Exception`
  handler. The generic 500 body stays `Internal Server Error`. Starlette re-raises;
  uvicorn would emit unstructured `Exception in ASGI application` on `uvicorn.error`;
  `UvicornAsgiExceptionFilter` drops that duplicate.
- `make_asyncio_exception_handler` (`context="asyncio"`) — `loop.set_exception_handler`
  for the lifespan of the app. This is the asyncio loop hook, not a uvicorn logger.
- `make_sys_excepthook` (`context="sys.excepthook"`) — installed from `main`, not
  from `create_app`.
- `install_fastmcp_logging` (`context="fastmcp"`) — see [context="fastmcp"](#contextfastmcp)
  below. Installed from `main`, not from `create_app`.

Awaited lifespan/startup failures are caught by uvicorn and are not uncaught; these
hooks do not see them.

### Stdlib bridges

Bridged stdlib loggers. A uvicorn event string is uvicorn's sentence, not a dotted app
event.

#### context="uvicorn"

`uvicorn.error` (startup, shutdown, warnings, errors, critical). That logger is not
error-only. Same child as the HTTP 500 hook.
`LifecycleManager.install_process_logging()` (from `main`, not `create_app`)
attaches `UvicornLogHandler` and the ASGI filter with `propagate=False`, and
sets the stdlib logger to DEBUG. `uvicorn.run(..., log_config=None)` skips
uvicorn's `dictConfig` that would otherwise set that level; without it, root
WARNING swallows INFO startup lines before the handler runs. A single-process
run emits these `msg` values, in order: `Started server process`, `Waiting
for application startup.`, `Application startup complete.`, `Uvicorn running
on …`, then on stop `Shutting down`, `Waiting for application shutdown.`,
`Application shutdown complete.`, `Finished server process`.

#### context="uvicorn.access"

`uvicorn.access` when `LOGGER__ENABLE_UVICORN_ACCESS_LOGS` is true (default).
`LifecycleManager.install_process_logging()` skips the access bridge when the flag is
false; `main` also passes `access_log=` so uvicorn emits nothing. Access is
logged on `http.response.start` while `CorrelationIdMiddleware` still holds
contextvars, so `correlation_id` is merged automatically. Install also sets
the stdlib `uvicorn.access` logger to DEBUG for the same `log_config=None`
reason as `uvicorn.error`. Probes, `/metrics`, and the MCP path are the HTTP
surface; there is no documentation UI.

#### context="fastmcp"

The `fastmcp` stdlib logger, bridged by `install_fastmcp_logging` in
[`fastmcp_log_handler.py`](fastmcp_log_handler.py). It is installed from `main`
via `install_process_logging`, not from `create_app`. Importing FastMCP attaches
Rich handlers and turns propagation off; this bridge replaces those handlers so an
unexpected tool, resource, or prompt failure, including its traceback, is JSON.
The client still receives the masked message.

Tests construct `UvicornAsgiExceptionFilter` / `UvicornLogHandler` and call
`.filter` / `.emit` without installing on the process logger.
`test_install.py` attaches to `uvicorn.error` / `uvicorn.access` and restores
handlers, filters, level, and propagate in `finally`.
`uvicorn.run(..., log_config=None)` keeps uvicorn's default `dictConfig` from
wiping the handlers.

## One instance, but not a singleton

An application has exactly one `LogManager`. A second one would just be a second pipeline writing
to the same stream under a different configuration, which nothing wants.

That single instance is a consequence of the wiring, not something the class enforces. `LogManager`
is deliberately *not* a singleton: the singleton pattern would put it back in global state and
recreate the import-order coupling this design exists to avoid. Construct it once in the
composition root and pass it down. Tests construct as many as they need.

## Why no `structlog.configure()`

`structlog.configure()` installs process-wide defaults. That is the global state this codebase
exists to avoid: logging behaviour would depend on import order, and a test that wanted a different
configuration would have to install it globally and then undo it. `LogManager` uses
`structlog.wrap_logger()` instead, which structlog documents as the way to use it "without any
global state". Two `LogManager` instances with different minimum levels can coexist in one process
without interfering — which is what makes logging testable.

## Output

One JSON object per line, on stdout:

```json
{"user_id": 42, "env": "dev", "app": "fastmcp-polyrepo-template", "instance": "api-1", "app.version": "1.0.0", "context": "UsersService", "level": "info", "ts": "2026-09-05T16:11:04.812733Z", "msg": "user.created"}
```

- `ts` — ISO 8601 / RFC 3339 in UTC with a `Z` suffix, which Datadog, ELK and Cloud Logging all
  parse natively. Renamed from structlog's default `timestamp`.
- `msg` — the log message. Renamed from structlog's default `event` by `EventRenamer`, which must
  stay immediately before the renderer since earlier processors read the `event` key.
- `context` — the name passed to `get_child_logger`, i.e. the component that emitted the record.
- `level` — the canonical level name.
- `env` — `ProcessIdentity.env` (`local` / `dev` / `staging` / `prod`). Not read from
  `LoggerConfig`.
- `app` — `ProcessIdentity.app_name`. Production passes `APP_NAME` from
  [`app_consts.py`](../config/app_consts.py). Not overridable in `.env`.
- `instance` — host name. `ProcessIdentity` fills `socket.gethostname()` when the caller
  omits it.
- `app.version` — `ProcessIdentity` fills `installed_app_version()` when the caller omits
  it. The composition root looks the version up once for `FastMCP(version=)` and passes
  that same string, so the log line and the server version match. `LogManager` only
  copies the four fields.
- `correlation_id` — present on records emitted during an HTTP request. Bound by
  `CorrelationIdMiddleware` via structlog contextvars for in-request loggers. The
  unhandled HTTP handler sits outside that context manager and passes the id as a
  kwarg from `request.state`.

Both renames happen once, in `LogManager._set_property_names()`.

## UTF-8

Records are encoded once, in the renderer, and written as bytes: `_serialize()` calls
`json.dumps(..., ensure_ascii=False).encode("utf-8")`, and `structlog.BytesLogger` writes the result
to a binary stream.

Encoding at the renderer rather than at the stream is what makes the output UTF-8 everywhere. A text
stream encodes using the platform's locale, which on Windows is still a legacy code page that raises
`UnicodeEncodeError` on most of Unicode. Bypassing the text layer removes that variable entirely —
`tests/unit/logger/log_manager/test_stdout.py` proves it by forcing `PYTHONIOENCODING=cp1252` and asserting the
output is still UTF-8.

The one trade-off: writing to `sys.stdout.buffer` bypasses the text layer's buffer, so log records
can appear out of order relative to plain `print()`. Do not mix the two; if something is worth
putting on stdout, log it.

## Output stream

`LogManager(config, identity, stream)` takes the logger config, a `ProcessIdentity`,
and a required binary stream. `LogManager` does not choose stdout.
`LifecycleManager` passes `sys.stdout.buffer` when `logger_stream` is omitted.
Production builds the identity with `APP_NAME` and the version it already resolved.
Tests pass a `BytesIO` or an open file, which is how the suite asserts against real
bytes instead of a mocked writer.

`flush()` drains the stream. Records are already flushed as they are written, so it only matters on
graceful shutdown. It does not close the stream — `LogManager` does not own stdout.

## Levels

`LoggerConfig.MIN_LOG_LEVEL` is a `LogLevel` enum whose members are exactly structlog's canonical
level names, so the level is validated by Pydantic at startup rather than by structlog at first
use. Filtering uses `structlog.make_filtering_bound_logger`, which discards records below the
minimum level before any processor runs. `ENABLE_UVICORN_ACCESS_LOGS` is not applied by
`LogManager`; `main` and `LifecycleManager` install or skip the access bridge.
