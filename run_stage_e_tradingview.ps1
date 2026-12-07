param(
    [switch]$SendTelegram
)

$ErrorActionPreference = "Stop"
$ProjectRoot = $PSScriptRoot
$Runner = Join-Path $ProjectRoot "stage_e_live_runner.py"
$Model = Join-Path $ProjectRoot "artifacts\stage_e\stage_e_model.json"
$Cache = Join-Path $ProjectRoot "data\tradingview_live_cache.csv"
$FfCache = Join-Path $ProjectRoot "data\forex_factory_cache.csv"
$FfHtml = Join-Path $ProjectRoot "data\forexfactory_calendar_saved.htm"
$FfHtmlImporter = Join-Path $ProjectRoot "refresh_forexfactory_saved_html.py"
$FfHtmlImportState = Join-Path $ProjectRoot "data\forexfactory_html_import_state.json"
$Updater = Join-Path $ProjectRoot "tradingview_live_update.py"
$HistoryScript = Join-Path $ProjectRoot "stage_e_live_history.py"
$HistoricalAnalysis = Join-Path $ProjectRoot "artifacts\new_discovery\analysis"
$XauRoot = "E:\work\XAU_gold\XAUUSD\raw"
$BidRoot = Join-Path $XauRoot "BID"
$AskRoot = Join-Path $XauRoot "ASK"
$HistoryOutput = Join-Path $ProjectRoot "artifacts\stage_e\live_history"
$Output = Join-Path $ProjectRoot "artifacts\stage_e\live_tradingview"
$State = Join-Path $ProjectRoot "artifacts\stage_e\live_tradingview_state.json"
$EnvFile = Join-Path $ProjectRoot ".env"

Write-Host "Weekly Forex Factory HTML input: $FfHtml"
Write-Host "Replace this file with the newly saved weekly calendar; the runner imports changes automatically."

foreach ($Required in @(
    $Runner, $Model, $Updater, $HistoryScript,
    $FfCache, $FfHtmlImporter,
    (Join-Path $HistoricalAnalysis "event_reactions.csv"),
    $BidRoot, $AskRoot
)) {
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
        "--ff-cache", $FfCache,
        "--ff-html-input", $FfHtml,
        "--ff-html-import-script", $FfHtmlImporter,
        "--ff-html-import-state", $FfHtmlImportState,
        "--update-script", $Updater,
        "--scraper-dir", $ProjectRoot,
        "--history-script", $HistoryScript,
        "--history-analysis-dir", $HistoricalAnalysis,
        "--bid-root", $BidRoot,
        "--ask-root", $AskRoot,
        "--history-output-dir", $HistoryOutput,
        "--model-rebuild-interval-hours", "24",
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
