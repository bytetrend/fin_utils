"""
[strategies], [column_sets], [component_sets] -- everything that differs per strategy.

Column and component lists are written once as named sets and referenced by name from
each strategy, so strategies that share a layout (Fast/Slow Reversal) share one list.
"""

import re
from typing import Self

from pydantic import Field, field_validator, model_validator

from log_schema import Column, ComponentMode, StrategyFamily
from settings.base_setting import BaseSetting
from settings.signals_setting import SignalsSetting

FLAG_PATTERN = r"C\d+"


class EntryScoreComponent(BaseSetting):
    """One weighted EntryScore component: a label, the column(s) it reads and how it is evaluated."""

    label: str
    columns: tuple[Column, ...]
    mode: ComponentMode

    @model_validator(mode="after")
    def _column_count(self) -> Self:
        expected = 2 if self.mode is ComponentMode.OR else 1
        if len(self.columns) != expected:
            raise ValueError(f"mode '{self.mode}' needs exactly {expected} column(s), got {len(self.columns)}")
        return self

    def as_tuple(self) -> tuple[str, str | tuple[str, str], str]:
        """(label, column or (columnA, columnB), mode) -- the shape the weight optimizer works with."""
        cols = tuple(c.value for c in self.columns)
        return self.label, (cols if self.mode is ComponentMode.OR else cols[0]), self.mode.value


class StrategySetting(BaseSetting):
    """[strategies.<Name>] -- one strategy of the pipeline. The table key is the strategy name."""

    name: str                                    # filled in from the table key
    family: StrategyFamily
    param_columns: str                           # name of a [column_sets] entry
    entry_score_components: str                  # name of a [component_sets] entry
    setup_flags: tuple[str, ...] = Field(min_length=1)   # flags that make a basic setup
    acc_flag: str                                # flag of the CVD acceleration test
    entry_rule: str                              # fallback EntryRule for logs without a params file
    extra_indicator_fields: tuple[str, ...]      # indicator fields on top of [signals].indicator_fields
    fallback_limits: dict[str, int | float]      # indicator limits for logs without a params file

    @field_validator("setup_flags")
    @classmethod
    def _flags(cls, flags: tuple[str, ...]) -> tuple[str, ...]:
        bad = [f for f in flags if not re.fullmatch(FLAG_PATTERN, f)]
        if bad:
            raise ValueError(f"flags must look like C<number>, got {bad}")
        return flags

    @field_validator("acc_flag")
    @classmethod
    def _acc_flag(cls, flag: str) -> str:
        if not re.fullmatch(FLAG_PATTERN, flag):
            raise ValueError(f"must look like C<number>, got '{flag}'")
        return flag

    @field_validator("entry_rule")
    @classmethod
    def _entry_rule(cls, rule: str) -> str:
        """Only flags, &, | and parentheses (the grammar analyze_signals.py evaluates)."""
        compact = re.sub(r"\s", "", rule)
        if not compact or "".join(re.findall(rf"{FLAG_PATTERN}|[&|()]", compact)) != compact:
            raise ValueError(f"cannot read EntryRule '{rule}'")
        return rule

    @field_validator("extra_indicator_fields")
    @classmethod
    def _extra_fields(cls, fields: tuple[str, ...]) -> tuple[str, ...]:
        return SignalsSetting.check_indicator_fields(fields)

    def fallback_params(self) -> dict[str, int | float | str]:
        """The indicator params used when a log has no params file (limits + EntryRule)."""
        return {**self.fallback_limits, "EntryRule": self.entry_rule}
