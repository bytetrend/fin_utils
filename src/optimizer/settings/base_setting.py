"""
Shared building blocks of the settings package: the strict immutable base model, the
ConfigError that collects every problem, the TOML reader and the environment-variable
overrides.

Lookup order for a value, first match wins:
    1. environment variable  ATS_<TABLE>_<KEY>  (nested tables: ATS_<TABLE>_<SUB>_<KEY>)
    2. config.<env>.toml     (env from --env or ATS_ENV, default dev; file is optional)
    3. config.toml
"""

import tomllib
import types
import typing
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from log_schema import EnvVar


class ConfigError(Exception):
    """Every configuration problem found at startup, reported together rather than one at a time."""

    def __init__(self, problems: list[str]) -> None:
        self.problems = tuple(problems)
        super().__init__("\n".join(self.problems))

    def __str__(self) -> str:
        lines = "\n".join(f"  - {p}" for p in self.problems)
        return f"Invalid configuration ({len(self.problems)} problem(s)):\n{lines}"


class BaseSetting(BaseModel):
    """Base of every settings model: immutable once loaded, unknown keys are an error."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class TomlSource:
    """Reads the TOML files and merges an environment overlay onto the base file."""

    @staticmethod
    def read(path: Path, required: bool) -> tuple[dict[str, Any], list[str]]:
        """Parsed TOML as a dict plus problems found; a missing optional file gives ({}, [])."""
        if not path.is_file():
            return {}, ([f"config file not found: {path}"] if required else [])
        try:
            with path.open("rb") as fh:
                return tomllib.load(fh), []
        except tomllib.TOMLDecodeError as exc:
            return {}, [f"{path}: {exc}"]

    @staticmethod
    def deep_merge(base: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
        """Tables are merged key by key; any other value in `override` replaces the base value."""
        merged = dict(base)
        for key, value in override.items():
            if isinstance(value, Mapping) and isinstance(merged.get(key), Mapping):
                merged[key] = TomlSource.deep_merge(merged[key], value)
            else:
                merged[key] = value
        return merged


class EnvOverrides:
    """Applies ATS_<TABLE>_<KEY> environment variables onto the merged TOML data.

    Only scalar and list fields of nested settings models are overridable (lists as
    comma-separated text). Dict-valued tables such as [strategies] are file-only.
    Any ATS_* variable that does not name a field is reported as a problem.
    """

    PREFIX = "ATS_"

    @classmethod
    def apply(cls, data: dict[str, Any], model: type[BaseModel],
              environ: Mapping[str, str]) -> tuple[dict[str, Any], list[str]]:
        """Returns (data with overrides applied, problems)."""
        known: set[str] = {v.value for v in EnvVar}
        result = cls._apply_model(dict(data), model, cls.PREFIX, environ, known)
        unknown = sorted(k for k in environ if k.upper().startswith(cls.PREFIX) and k.upper() not in known)
        problems = [f"environment variable {k} does not match any setting" for k in unknown]
        return result, problems

    @classmethod
    def _apply_model(cls, data: dict[str, Any], model: type[BaseModel], prefix: str,
                     environ: Mapping[str, str], known: set[str]) -> dict[str, Any]:
        upper_env = {k.upper(): v for k, v in environ.items()}
        for name, field in model.model_fields.items():
            env_name = f"{prefix}{name.upper()}"
            annotation = field.annotation
            if isinstance(annotation, type) and issubclass(annotation, BaseModel):
                sub = data.get(name)
                sub = dict(sub) if isinstance(sub, Mapping) else {}
                data[name] = cls._apply_model(sub, annotation, f"{env_name}_", environ, known)
                continue
            if cls._is_mapping(annotation):
                continue  # file-only table
            known.add(env_name)
            if env_name in upper_env:
                raw = upper_env[env_name]
                data[name] = [p.strip() for p in raw.split(",") if p.strip()] if cls._is_list(annotation) else raw
        return data

    @staticmethod
    def _is_list(annotation: Any) -> bool:
        return typing.get_origin(annotation) in (list, tuple)

    @staticmethod
    def _is_mapping(annotation: Any) -> bool:
        origin = typing.get_origin(annotation)
        if origin in (typing.Union, types.UnionType):
            return any(EnvOverrides._is_mapping(a) for a in typing.get_args(annotation))
        return origin in (dict, Mapping)
