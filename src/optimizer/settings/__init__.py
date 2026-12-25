"""
Settings of the ATS optimizer pipeline, loaded from src/optimizer/config/config.toml.

Typical use in a script's main():
    config = ConfigLoader.load_or_exit()
    ConfigLoader.add_env_argument(parser)
"""

from settings.base_setting import ConfigError
from settings.load_setting import Config, ConfigLoader
from settings.strategy_setting import StrategySetting

__all__ = ["Config", "ConfigError", "ConfigLoader", "StrategySetting"]
