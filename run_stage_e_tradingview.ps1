param(
    [switch]$SendTelegram
)

$ErrorActionPreference = "Stop"
$ProjectRoot = $PSScriptRoot
$Runner = Join-Path $ProjectRoot "stage_e_live_runner.py"
$Model = Join-Path $ProjectRoot "artifacts\stage_e\stage_e_model.json"
$Cache = Join-Path $ProjectRoot "data\tradingview_live_cache.csv"
$Updater = Join-Path $ProjectRoot "tradingview_live_update.py"
$Output = Join-Path $ProjectRoot "artifacts\stage_e\live_tradingview"
$State = Join-Path $ProjectRoot "artifacts\stage_e\live_tradingview_state.json"
$EnvFile = Join-Path $ProjectRoot ".env"

foreach ($Required in @($Runner, $Model, $Updater, (Join-Path $ProjectRoot "data\forex_factory_cache.csv"))) {
    if (-not (Test-Path $Required)) {
        throw "Required file not found: $Required"
    }
}

Push-Location $ProjectRoot
try {
    $RunnerArgs = @(
        "-3", $Runner,
        "--model", $Model,
        "--cache", $Cache,
        "--update-script", $Updater,
        "--scraper-dir", $ProjectRoot,
        "--timezone", "Europe/Chisinau",
        "--refresh-seconds", "10",
        "--lookback-hours", "12",
        "--startup-grace-seconds", "300",
        "--output-dir", $Output,
        "--state", $State,
        "--env-file", $EnvFile
    )

    if ($SendTelegram) {
        $RunnerArgs += "--send-telegram"
        Write-Host "Stage E live: TradingView source + Telegram ENABLED"
    }
    else {
        Write-Host "Stage E live: dry-run mode; Telegram is disabled"
        Write-Host "To send Telegram messages, run: .\run_stage_e_tradingview.ps1 -SendTelegram"
    }

    & py @RunnerArgs
    if ($LASTEXITCODE -ne 0) {
        throw "Stage E runner exited with code $LASTEXITCODE"
    }
}
finally {
    Pop-Location
}
