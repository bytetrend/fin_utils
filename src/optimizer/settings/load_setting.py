"""
Builds the immutable Config object from config/config.toml (+ overlay + environment)
and validates it at startup, before any log file is touched.
"""

import argparse
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Self

from pydantic import Field, ValidationError, model_validator

from log_schema import Column, Environment, EnvVar
from settings.base_setting import BaseSetting, ConfigError, EnvOverrides, TomlSource
from settings.optimizer_setting import OptimizerSetting
from settings.paths_setting import PathsSetting
from settings.reports_setting import ReportsSetting
from settings.signals_setting import SignalsSetting
from settings.strategy_setting import EntryScoreComponent, StrategySetting


class Config(BaseSetting):
    """The whole pipeline configuration. Passed to the code that needs it; never read from files there."""

    paths: PathsSetting
    signals: SignalsSetting
    optimizer: OptimizerSetting
    reports: ReportsSetting
    column_sets: dict[str, tuple[Column, ...]]
    component_sets: dict[str, tuple[EntryScoreComponent, ...]]
    strategies: dict[str, StrategySetting] = Field(min_length=1)

    @model_validator(mode="before")
    @classmethod
    def _name_strategies(cls, data: Any) -> Any:
        """Each [strategies.<Name>] table gets its key as `name`."""
        if isinstance(data, Mapping) and isinstance(data.get("strategies"), Mapping):
            strategies = {k: ({"name": k, **v} if isinstance(v, Mapping) else v)
                          for k, v in data["strategies"].items()}
            data = {**data, "strategies": strategies}
        return data

    @model_validator(mode="after")
    def _check_references(self) -> Self:
        """Every set a strategy names must exist; all missing references are reported together."""
        problems = []
        for key, strategy in self.strategies.items():
            if strategy.name != key:
                problems.append(f"strategies.{key}.name must be '{key}' (or left out)")
            if strategy.param_columns not in self.column_sets:
                problems.append(f"strategies.{key}.param_columns: no [column_sets] entry '{strategy.param_columns}'")
            if strategy.entry_score_components not in self.component_sets:
                problems.append(f"strategies.{key}.entry_score_components: no [component_sets] entry "
                                f"'{strategy.entry_score_components}'")
        default_set = self.optimizer.entryscore_weight.default_component_set
        if default_set not in self.component_sets:
            problems.append(f"optimizer.entryscore_weight.default_component_set: no [component_sets] entry '{default_set}'")
        if problems:
            raise ValueError("; ".join(problems))
        return self

    @property
    def strategy_names(self) -> tuple[str, ...]:
        """Strategy names in the order of config.toml (the order the pipeline processes them)."""
        return tuple(self.strategies)

    def strategy(self, name: str) -> StrategySetting:
        """The settings of one strategy; KeyError names the known strategies."""
        try:
            return self.strategies[name]
        except KeyError:
            raise KeyError(f"unknown strategy '{name}', configured: {list(self.strategies)}") from None

    def strategy_for_file(self, path: str | os.PathLike[str]) -> str | None:
        """Strategy whose '<Name>-' prefix starts the file name, else None. O(#strategies)."""
        filename = Path(path).name
        return next((name for name in self.strategies if filename.startswith(f"{name}-")), None)

    def param_columns(self, strategy: str) -> list[str]:
        """Tunable merged-CSV columns of a strategy, as plain strings."""
        return [c.value for c in self.column_sets[self.strategy(strategy).param_columns]]

    def entry_score_components(self, strategy: str | None) -> list[tuple[str, str | tuple[str, str], str]]:
        """EntryScore components of a strategy, or the default set for an unknown/None strategy."""
        if strategy in self.strategies:
            set_name = self.strategies[strategy].entry_score_components
        else:
            set_name = self.optimizer.entryscore_weight.default_component_set
        return [c.as_tuple() for c in self.component_sets[set_name]]

    def indicator_fields(self, strategy: str) -> list[str]:
        """Raw indicator-log fields read for a strategy: the shared list plus its extras."""
        return [*self.signals.indicator_fields, *self.strategy(strategy).extra_indicator_fields]


class ConfigLoader:
    """Finds, merges, overrides and validates the configuration files."""

    BASE_FILE = "config.toml"
    OVERLAY_FILE = "config.{env}.toml"

    @staticmethod
    def default_dir() -> Path:
        """src/optimizer/config, next to the scripts."""
        return Path(__file__).resolve().parent.parent / "config"

    @classmethod
    def load(cls, env: str | None = None, config_dir: Path | None = None,
             environ: Mapping[str, str] | None = None) -> Config:
        """Loads the Config or raises ConfigError listing every problem found."""
        environ = os.environ if environ is None else environ
        problems: list[str] = []

        env_name = env or environ.get(EnvVar.ENV) or Environment.DEV
        if env_name not in {e.value for e in Environment}:
            problems.append(f"{EnvVar.ENV}: unknown environment '{env_name}', use one of "
                            f"{[e.value for e in Environment]}")
            env_name = Environment.DEV
        folder = Path(config_dir or environ.get(EnvVar.CONFIG_DIR) or cls.default_dir())

        base, base_problems = TomlSource.read(folder / cls.BASE_FILE, required=True)
        overlay, overlay_problems = TomlSource.read(folder / cls.OVERLAY_FILE.format(env=env_name), required=False)
        problems += base_problems + overlay_problems
        if base_problems:
            raise ConfigError(problems)  # nothing sensible to validate without the base file

        data, env_problems = EnvOverrides.apply(TomlSource.deep_merge(base, overlay), Config, environ)
        problems += env_problems
        try:
            config = Config.model_validate(data)
        except ValidationError as exc:
            problems += [line for err in exc.errors() for line in cls._describe(err)]
            config = None
        if problems or config is None:
            raise ConfigError(problems)
        return config

    @classmethod
    def load_or_exit(cls, argv: Sequence[str] | None = None) -> Config:
        """Loads the Config for a script's command line (only --env is read here); exits 2 on ConfigError."""
        pre = argparse.ArgumentParser(add_help=False)
        cls.add_env_argument(pre)
        known, _ = pre.parse_known_args(sys.argv[1:] if argv is None else argv)
        try:
            return cls.load(env=known.env)
        except ConfigError as exc:
            print(exc, file=sys.stderr)
            sys.exit(2)

    @staticmethod
    def add_env_argument(parser: argparse.ArgumentParser) -> None:
        """Registers --env so it shows in --help and is accepted by the script's own parser."""
        parser.add_argument("--env", choices=[e.value for e in Environment], default=None,
                            help=f"configuration environment: loads config.<env>.toml over config.toml "
                                 f"(default: ${EnvVar.ENV} or {Environment.DEV})")

    @staticmethod
    def _describe(error: Mapping[str, Any]) -> list[str]:
        """One readable line per problem; a cross-reference error may hold several, split on '; '."""
        location = ".".join(str(p) for p in error.get("loc", ()))
        value = error.get("input")
        if error.get("type") == "enum":
            message = "unknown name; see log_schema.py for the allowed values"
        else:
            message = str(error.get("msg", "invalid")).removeprefix("Value error, ")
        scalar = not isinstance(value, (Mapping, list, tuple)) and value is not None
        shown = f" (got {value!r})" if scalar and "got " not in message else ""
        if not location:  # model-level validator: each reference problem names its own location
            return message.split("; ")
        return [f"{location}: {message}{shown}"]
