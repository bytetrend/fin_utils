"""[optimizer] -- defaults of the ats_* optimizer scripts (each still overridable on the command line)."""

from typing import Literal

from pydantic import Field

from settings.base_setting import BaseSetting


class ParamOptimizerSetting(BaseSetting):
    """[optimizer.param] -- ats_param_optimizer.py (grid search)."""

    top_n: int = Field(gt=0)            # top single parameters carried into the combo search
    max_candidates: int = Field(gt=1)   # distinct thresholds tested per parameter (quantile-spaced)


class OptunaOptimizerSetting(BaseSetting):
    """[optimizer.optuna] -- ats_optuna_optimizer.py (Bayesian threshold search)."""

    n_trials: int = Field(gt=0)
    cv_folds: int = Field(ge=1)   # 1 = no cross-validation of the objective


class FeatureImportanceSetting(BaseSetting):
    """[optimizer.feature_importance] -- ats_feature_importance.py."""

    model: Literal["random_forest", "gradient_boosting"]
    cv_folds: int = Field(ge=2)
    min_trades_for_model: int = Field(gt=0)


class EntryScoreWeightSetting(BaseSetting):
    """[optimizer.entryscore_weight] -- ats_entryscore_weight_optimizer.py."""

    n_trials: int = Field(gt=0)
    cv_folds: int = Field(ge=1)
    max_weight: int = Field(gt=0)
    min_threshold_frac: float = Field(ge=0, lt=1)
    default_component_set: str   # [component_sets] entry used when the strategy is not known


class OptimizerSetting(BaseSetting):
    """Values shared by all ats_* optimizers plus one sub-table per script."""

    min_n: int = Field(gt=0)                       # minimum trades in a filtered subset
    seed: int                                      # random seed for reproducibility
    test_fraction: float = Field(gt=0, lt=1)       # chronologically last share held out as test set
    param: ParamOptimizerSetting
    optuna: OptunaOptimizerSetting
    feature_importance: FeatureImportanceSetting
    entryscore_weight: EntryScoreWeightSetting
