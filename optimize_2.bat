@echo off
REM ======================================================================================
REM  ATS optimizer pipeline.
REM  Tuning values (n_trials, cv_folds, min_n, horizon, ...) and default folders come from
REM  src\optimizer\config\config.toml; a flag below only overrides it for this run.
REM  Optional: set ATS_ENV=prod to load config.prod.toml over config.toml.
REM ======================================================================================
setlocal EnableDelayedExpansion

set "REPO=C:\Invest\repo\fin_utils"
set "PY=%REPO%\.venv\Scripts\python.exe"
set "SRC=%REPO%\src\optimizer"

REM Same folder as [paths] out_dir in config.toml; used to name the per-strategy CSV/JSON files.
set "OUT=C:\Invest\logs\merged"

REM Strategies, in pipeline order.
set "STRATEGIES=AtsFastReversal AtsSlowReversal AtsTrendAcceleration"

REM Optional extra log folder for the merge/build steps, e.g. set "EXTRA_DIR=1222". Empty = none.
set "EXTRA_DIR="
set "EXTRA="
if defined EXTRA_DIR set "EXTRA=--extra-dir %EXTRA_DIR%"

set "FAILED="

REM ---- 1. Merge trades and orders, build signals -------------------------------------
call :run merge_trades.py %EXTRA%
call :run merge_trade_and_orders.py %EXTRA%
call :run build_signals.py %EXTRA%

REM ---- 2. Performance reports ---------------------------------------------------------
for %%S in (%STRATEGIES%) do (
    call :run ats_performance_report.py "%OUT%\%%S-merged.csv" --excel "%OUT%\%%S-report.xls"
)

REM ---- 3. Signal analysis and optimizers, per strategy --------------------------------
for %%S in (%STRATEGIES%) do (
    set "CSV=%OUT%\%%S-merged.csv"
    call :run analyze_signals.py --strategy %%S
    call :run ats_optuna_optimizer.py   --output "%OUT%\%%S-optuna_optimized.json"            "!CSV!"
    call :run ats_feature_importance.py --output "%OUT%\%%S_feature_importance_report.json" "!CSV!"
    call :run ats_param_optimizer.py    --output "%OUT%\%%S-param_optimized.json"             "!CSV!"
    REM call :run ats_entryscore_weight_optimizer.py --output "%OUT%\%%S_entryscore_weights_optimizer.json" "!CSV!"
)

echo.
if defined FAILED (
    echo FAILED steps:!FAILED!
    exit /b 1
)
echo All steps completed.
exit /b 0

REM ---- run SCRIPT [ARGS...]: runs one script, records a failure and continues ---------
:run
echo.
echo ==== %* ====
"%PY%" "%SRC%\%~1" %2 %3 %4 %5 %6 %7 %8 %9
if errorlevel 1 set "FAILED=!FAILED! %~1"
exit /b 0
