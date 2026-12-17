# GlobalWits MCP installer for Antigravity (Windows).
#
# One-liner (clones into %USERPROFILE%\globalwits-mcp):
#   irm https://raw.githubusercontent.com/zishaan1911/globalwits-mcp/main/install.ps1 | iex
#
# Or, from a cloned copy of the repo:
#   powershell -ExecutionPolicy Bypass -File .\install.ps1
#
# It is safe to run again: it updates the code, dependencies and Antigravity config in place.

$ErrorActionPreference = 'Stop'
$RepoUrl = 'https://github.com/zishaan1911/globalwits-mcp.git'
$ServerName = 'globalwits'

function Write-Step($msg) { Write-Host "==> $msg" -ForegroundColor Cyan }

# --- 1. Locate (or fetch) the project -------------------------------------------------------
if ($PSScriptRoot -and (Test-Path (Join-Path $PSScriptRoot 'pyproject.toml'))) {
    $Root = $PSScriptRoot
} else {
    $Root = if ($env:GLOBALWITS_INSTALL_DIR) { $env:GLOBALWITS_INSTALL_DIR } else { Join-Path $env:USERPROFILE 'globalwits-mcp' }
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
        throw 'Git is required. Install it from https://git-scm.com/download/win and run this again.'
    }
    if (Test-Path (Join-Path $Root '.git')) {
        Write-Step "Updating $Root"
        git -C $Root pull --ff-only
    } else {
        Write-Step "Cloning into $Root"
        git clone $RepoUrl $Root
    }
}
Set-Location $Root

# --- 2. Find Python 3.11+ -------------------------------------------------------------------
Write-Step 'Looking for Python 3.11 or newer'
$Python = $null
foreach ($candidate in @(@('py', '-3'), @('python'), @('python3'))) {
    $exe = $candidate[0]
    if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
    $pyArgs = @($candidate | Select-Object -Skip 1) + @('-c', 'import sys; print(sys.version_info >= (3, 11))')
    try { $ok = & $exe @pyArgs } catch { continue }
    if ($ok -eq 'True') { $Python = $candidate; break }
}
if (-not $Python) {
    throw 'Python 3.11+ not found. Install it from https://www.python.org/downloads/ (tick "Add python.exe to PATH") and run this again.'
}

# --- 3. Virtual environment & dependencies --------------------------------------------------
$VenvPython = Join-Path $Root '.venv\Scripts\python.exe'
if (-not (Test-Path $VenvPython)) {
    Write-Step 'Creating virtual environment (.venv)'
    $venvArgs = @($Python | Select-Object -Skip 1) + @('-m', 'venv', '.venv')
    & $Python[0] @venvArgs
}
Write-Step 'Installing Python dependencies'
& $VenvPython -m pip install --upgrade pip --quiet
& $VenvPython -m pip install -e . --quiet
if ($LASTEXITCODE -ne 0) { throw 'pip install failed.' }

Write-Step 'Installing Playwright Chromium'
& $VenvPython -m playwright install chromium
if ($LASTEXITCODE -ne 0) { throw 'Playwright browser install failed.' }

if (-not (Test-Path '.env') -and (Test-Path '.env.example')) {
    Copy-Item '.env.example' '.env'
}

# --- 4. Register the MCP server with Antigravity --------------------------------------------
$ConfigDir = Join-Path $env:USERPROFILE '.gemini\config'
$McpConfig = Join-Path $ConfigDir 'mcp_config.json'
New-Item -ItemType Directory -Force $ConfigDir | Out-Null

Write-Step "Registering '$ServerName' in $McpConfig"
$config = $null
if (Test-Path $McpConfig) {
    $raw = Get-Content $McpConfig -Raw
    if ($raw -and $raw.Trim()) {
        Copy-Item $McpConfig "$McpConfig.bak" -Force
        $config = $raw | ConvertFrom-Json
    }
}
if (-not $config) { $config = [pscustomobject]@{} }
if (-not $config.PSObject.Properties['mcpServers']) {
    $config | Add-Member -NotePropertyName mcpServers -NotePropertyValue ([pscustomobject]@{})
}
$entry = [pscustomobject]@{
    command = $VenvPython
    args    = @('-m', 'globalwits_mcp.server')
    env     = [pscustomobject]@{
        GLOBALWITS_BASE_URL = 'https://g4.globalwits.cn'
        GLOBALWITS_HEADLESS = 'false'
    }
}
if ($config.mcpServers.PSObject.Properties[$ServerName]) {
    $config.mcpServers.$ServerName = $entry
} else {
    $config.mcpServers | Add-Member -NotePropertyName $ServerName -NotePropertyValue $entry
}
$json = $config | ConvertTo-Json -Depth 20
[IO.File]::WriteAllText($McpConfig, $json, (New-Object Text.UTF8Encoding($false)))

# --- 5. Install the Antigravity skill globally ----------------------------------------------
$SkillSrc = Join-Path $Root '.agents\skills\globalwits-reporting'
$SkillDst = Join-Path $ConfigDir 'skills\globalwits-reporting'
Write-Step "Installing skill to $SkillDst"
New-Item -ItemType Directory -Force $SkillDst | Out-Null
Copy-Item (Join-Path $SkillSrc '*') $SkillDst -Recurse -Force

Write-Host ''
Write-Host 'Done!' -ForegroundColor Green
Write-Host "  Project:    $Root"
Write-Host '  Next steps:'
Write-Host '    1. Restart Antigravity (or reload MCP servers) so it picks up the "globalwits" server.'
Write-Host '    2. Ask the agent: "open the GlobalWits Report Studio", then use Sign-in settings'
Write-Host '       to save your GlobalWits login.'
