"""[signals] -- how indicator logs are read into signals (build_signals.py, analyze_signals.py)."""

from pydantic import Field, field_validator

from log_schema import Column, ColumnPrefix
from settings.base_setting import BaseSetting


class SignalsSetting(BaseSetting):
    """Indicator fields and forward horizon shared by the signal builders and analysers."""

    horizon: int = Field(gt=0)                 # forward bars kept per signal
    flag_count: int = Field(gt=0)              # condition flags C1..C<flag_count> read from the logs
    indicator_fields: tuple[str, ...]          # raw log field names copied onto every signal

    @field_validator("indicator_fields")
    @classmethod
    def _known_fields(cls, fields: tuple[str, ...]) -> tuple[str, ...]:
        """Each field must be a known indicator column (Column.IND_<...> once merged)."""
        return SignalsSetting.check_indicator_fields(fields)

    @staticmethod
    def check_indicator_fields(fields: tuple[str, ...]) -> tuple[str, ...]:
        """Raises ValueError listing every field that has no ``ind_<field>`` Column member."""
        known = set(Column.values())
        unknown = [f for f in fields if f"{ColumnPrefix.IND}{f}" not in known]
        if unknown:
            raise ValueError(f"unknown indicator field(s) {unknown}; add them to log_schema.Column first")
        if len(set(fields)) != len(fields):
            raise ValueError("indicator fields must not repeat")
        return fields

    @property
    def flag_fields(self) -> list[str]:
        """['C1', 'C2', ..., 'C<flag_count>']."""
        return [f"{ColumnPrefix.FLAG}{i}" for i in range(1, self.flag_count + 1)]
