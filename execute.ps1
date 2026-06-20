# execute.ps1 - run the full tweetscan pipeline end to end:
#   fetch (Scweet -> SQLite) -> score (LLM verdicts) -> digest (Telegram).
#
# Usage (from the project root):
#   .\execute.ps1
#
# Requires .env with AUTH_TOKEN and TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID.
# The scoring backend comes from SCORE_PROVIDER in .env / config (default
# claude_cli). Set SCORE_PROVIDER=codex_cli or =deepseek to switch.

Write-Host "== tweetscan: fetch -> score -> digest ==" -ForegroundColor Cyan

Write-Host "`n[1/3] Fetching tweets for configured accounts..." -ForegroundColor Yellow
uv run tweetscan tweets
if ($LASTEXITCODE -ne 0) { Write-Host "fetch failed (exit $LASTEXITCODE)" -ForegroundColor Red; exit $LASTEXITCODE }

Write-Host "`n[2/3] Scoring new tweets..." -ForegroundColor Yellow
uv run tweetscan score
if ($LASTEXITCODE -ne 0) { Write-Host "score failed (exit $LASTEXITCODE)" -ForegroundColor Red; exit $LASTEXITCODE }

Write-Host "`n[3/3] Sending digest to Telegram..." -ForegroundColor Yellow
uv run tweetscan digest
if ($LASTEXITCODE -ne 0) { Write-Host "digest failed (exit $LASTEXITCODE)" -ForegroundColor Red; exit $LASTEXITCODE }

Write-Host "`nDone." -ForegroundColor Green
