# CLAUDE.md

## Python 3.14 Coding Standards

* Target Python 3.14 and follow current PEP 8 conventions.
* Choose object-oriented encapsulation for stateful components with clear invariants, and functional style (pure functions, immutable data) for stateless transforms. Prefer clarity over cleverness.
* Consider time and space complexity (Big-O, not just `O(log n)`) on hot paths and large inputs; avoid premature micro-optimizations.
* Annotate all function parameters and return values. Use built-in generics (`list[str]`, `dict[str, int]`, `X | None`) and PEP 695 generic syntax (`def first[T](items: list[T]) -> T:`), importing from `typing` only when needed (`Protocol`, `Callable`, `Any`, `TypeIs`).
* Omit `from __future__ import annotations` and quoted forward references—Python 3.14 defers annotation evaluation by default. Use `annotationlib.get_annotations()` instead of reading `__annotations__` directly.
* Never put `return`, `break`, or `continue` inside a `finally` block.
* Write concise docstrings for every public module, class, and function explaining intent, non-obvious edge cases, and complexity when relevant.
* Organize code into focused modules by responsibility. Do not shadow Python's standard library—for example, name a custom logging module `app_logging.py` or `log_config.py`, not `logging.py`.

Coding requirements for this repository. Follow them when writing or modifying code.

## 1. Encapsulate as much as possible

* Group related behavior and state into classes; avoid loose module-level functions and scripts that do work at import time.
* Each class owns one responsibility and hides its details behind a small public interface.
* Example: a class `ArizeFetcher` encapsulates all code that accesses and downloads data from Arize (client creation, windowing/sharding, export, trimming). Callers use `ArizeFetcher`; they never touch the Arize SDK directly.
* Likewise, put assembly/output, Kafka publishing, and CLI/argument parsing in their own classes (e.g. `SpanAssembler`, `ShardPublisher`, `Cli`).
* Keep `main()` thin: parse arguments, build the objects, call them.

## 2. Configuration with TOML

Configuration lives in files, validated at startup, before Arize, Kafka or Snowflake are touched. Rule 3 (Enums) still holds for names and fixed choices; the values that differ between runs or environments belong in TOML.

* **Files (`config/`):** `config.toml` holds every value that is the same in every environment and is the only place it is written. `config.dev.toml` and `config.prod.toml` hold only what differs (topic, brokers, database). Use the standard library `tomllib`.
* **Tables map to settings groups:** one table per group (`[loader]`, `[arize]`, `[kafka]`), one Pydantic model per group in the `settings/` package (rule 7), one file per group (`arize_setting.py`, `kafka_setting.py`, ...), with a `base_setting.py` for the shared lookup and a `load_setting.py` that builds a `Config` object. A key is the field name; the environment variable is the prefix plus the field name in upper case.
* **Lookup order, first match wins:** environment variable, then the file of the environment, then `config.toml`. The environment name comes from `--env` or `LOADER_ENV` (default `dev`).
* **Secrets come from environment variables only** (`ARIZE_API_KEY`, `KAFKA_SASL_USERNAME`, `KAFKA_SASL_PASSWORD`; names in `EnvVar`, rule 3). Refuse to start if a secret is written in a TOML file. Never log a secret.
* **Strict:** forbid unknown tables and keys (`extra="forbid"`), so a typing mistake is an error. Validate ranges and cross-field rules in the model.
* **Report every problem at once, not the first one only, as a `ConfigError`, and exit with status 2.**
* **No tuning values in code:** shard counts, concurrency, retry attempts and delays, chunk size, `linger.ms`, `batch.size`, the maximum message size, log level and format, state directory all come from the settings. The code holds only the Enums of rule 3 and the constants that are not tunable (for example the compression type, which is always `lz4`).
* Settings objects are immutable once loaded and are passed to the classes that need them (rule 1); classes do not read the environment or the files themselves.

## 3. Use Enums for strings and configuration

* No magic strings or numbers scattered through the code. Put them in `enum.Enum` (or `StrEnum` / `IntEnum`) classes.
* Examples: output formats (`OutputFormat.CSV | JSON | PARQUET | NONE`), column names (`SpanColumn.SPAN_ID = "context.span_id"`), environment variable names (`EnvVar.ARIZE_API_KEY`), and defaults such as space id, project name, timezone, buffer minutes, shard counts.
* Use `StrEnum` when the value is used directly as a string (e.g. argparse `choices`, dict keys, column names).
* Reference the member (`OutputFormat.CSV`), not its literal value.

## 4. Use context managers to open and clean up resources

* Anything that must be released (Arize clients, thread pools, temp/shard directories, open files, parquet writers, Kafka producers) is managed with `with`.
* Classes that own resources implement `__enter__` / `__exit__` (or use `contextlib.contextmanager`) so cleanup happens automatically, including on errors. Example: `with ArizeFetcher(...) as fetcher:`
* Do not rely on `try/finally` scattered through callers or on manual `close()` calls when a context manager can do it.
* Use `tempfile.TemporaryDirectory` / `ThreadPoolExecutor` / `open` as context managers rather than managing them by hand.

## 5. Every function belongs to a class; use `@staticmethod` for self-less helpers

* If a function does not need `self` (or `cls`) but is only called by, and only relates to, one class, make it a `@staticmethod` on that class instead of a module-level function.
* Use `@classmethod` for alternative constructors or when `cls` is needed.
* **Result:** all behavior lives on a class; the only module-level callable allowed is the thin entry point (`main`).

## 6. Use asyncio for remote calls when possible and sensible

* When calling remote systems (HTTP APIs, Arize, Kafka, databases), look for the chance to use Python `asyncio` and use it when it is possible and makes sense.
* Prefer async clients/libraries and `asyncio.gather` / `asyncio.TaskGroup` (with a `Semaphore` to bound concurrency) over threads for I/O-bound fan-out.
* If a library is blocking-only, wrap the call with `asyncio.to_thread` rather than forcing async where it adds nothing. Keep plain synchronous code when there is no real concurrency benefit.
* Async resources use `async with` (`__aenter__` / `__aexit__`), consistent with rule 4.

## 7. Use Pydantic for JSON and related data

* Use Pydantic models (`pydantic.BaseModel`) to parse, validate, and serialize JSON, and to encapsulate related data (API payloads, config, messages).
* Do not pass raw `dict`s around; parse into a model at the boundary (`model_validate` / `model_validate_json`) and serialize with `model_dump` / `model_dump_json`.
* Add `pydantic` to the project dependencies via `uv add`.

## 8. Use dataclasses for structured value objects

* Use the `dataclasses` module to store, pass around, and compare structured data without repetitive boilerplate (`__init__`, `__repr__`, `__eq__`), i.e. Scala-style case classes.
* Make them immutable by default: `@dataclass(frozen=True, slots=True)`; use `order=True` when ordering is needed.
* When a value object must be mutable (e.g. the producer's counters), use `@dataclass(slots=True)` without `frozen`. Never use `unsafe_hash=True`: it hashes fields that can change and silently breaks sets and dicts. Anything used as a dict key or set member must be `frozen=True`.
* Use dataclasses for internal value objects (e.g. a shard's time window); use Pydantic (rule 7) when data crosses a boundary and needs validation or JSON handling.

## 9. Caching & Memoization (asyncio + threads)

* Cache only after measuring or on clearly repeated expensive work; keep functions pure, inputs hashable, and return values immutable (`tuple`, `frozenset`, frozen dataclasses).
* Use `functools.cache` for small, fixed-domain sync lookups and `functools.lru_cache(maxsize=...)` for bounded sync lookups. Never decorate instance methods with either—it retains `self`.
* Use `functools.cached_property` only on instances with immutable backing state; do not assume concurrent first reads are serialized across threads.
* Do not use `functools` caches on `async def` functions. Avoid caching raw `asyncio.Task` / `Future` objects across event loops or threads.
* Prevent async stampedes: coalesce concurrent misses for the same key (single-flight) and evict failed lookups so transient errors are not pinned.
* Never cancel a shared in-flight fetch just because one waiter was cancelled; shield the producer or decouple waiter cancellation from fill.
* Do not hold a `threading.Lock` across `await`, and do not use `asyncio.Lock` to guard state touched by worker threads.
* Treat caches shared with `asyncio.to_thread` / `ThreadPoolExecutor` as concurrent: guard compound check-then-set or eviction with a `threading.Lock`, or isolate caches per thread/loop.
* Never cache values that depend on current time, randomness, locale, environment, or caller permissions.
* Expose a clear hook (`cache_clear()` or injected store) so tests reset state between cases and event loops.

## 10. Python Collection Guidelines

* `frozenset`: Use when you need unique, unordered elements that must be immutable or hashable—such as dictionary keys, nested sets (e.g., undirected graph edges), memoization cache keys (`frozenset(kwargs.items())`), or module-level constants (`ALLOWED_TYPES = frozenset(...)`) to prevent accidental mutation while keeping O(1) lookups.
* `set`: Use for mutable collections of unique items where membership testing (`in`), deduplication, or set operations (union, intersection, difference) are the primary operations.
