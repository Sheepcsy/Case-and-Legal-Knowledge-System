[CmdletBinding()]
param(
    [switch]$Model
)

$ErrorActionPreference = 'Stop'
$toolsPath = 'D:\tools'
$modelPath = Join-Path $toolsPath 'ollama-models'
$installerPath = Join-Path $toolsPath 'OllamaSetup.exe'
New-Item -ItemType Directory -Path $toolsPath -Force | Out-Null

if (-not $Model) {
    if (Test-Path -LiteralPath $installerPath -PathType Leaf) {
        Write-Host "Installer already exists: $installerPath"
        return
    }
    $partial = "$installerPath.part"
    $downloadUrl = 'https://ollama.com/download/OllamaSetup.exe'
    curl.exe --fail --location --retry 3 --connect-timeout 15 --noproxy '*' --continue-at - --output $partial $downloadUrl
    if ($LASTEXITCODE -ne 0) {
        throw 'Installer download failed. Run this step again to resume.'
    }
    Move-Item -LiteralPath $partial -Destination $installerPath
    Write-Host "Installer saved: $installerPath"
    return
}

$ollamaCommand = Get-Command ollama.exe -CommandType Application -ErrorAction SilentlyContinue
$candidatePaths = @(
    (Join-Path $toolsPath 'Ollama\ollama.exe')
    (Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe')
)
if ($ollamaCommand) {
    $candidatePaths += $ollamaCommand.Source
}
$ollamaExe = $candidatePaths |
    Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } |
    Select-Object -First 1
if (-not $ollamaExe) {
    throw "Ollama is not installed. Run $installerPath first."
}

# A separate loopback port ensures this process uses the D: model directory,
# even if the tray application is already running with another directory.
$localHost = '127.0.0.1:11435'
$origin = "http://$localHost"
$tcp = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 11435)
try {
    $tcp.Start()
} catch {
    throw 'Port 11435 is occupied. Close that listener and run this step again.'
} finally {
    $tcp.Stop()
}

New-Item -ItemType Directory -Path $modelPath -Force | Out-Null
$savedHost = $env:OLLAMA_HOST
$savedModels = $env:OLLAMA_MODELS
$savedNoProxy = $env:NO_PROXY
$server = $null
try {
    $env:OLLAMA_HOST = $localHost
    $env:OLLAMA_MODELS = $modelPath
    $env:NO_PROXY = (@($savedNoProxy, '127.0.0.1', 'localhost') | Where-Object { $_ }) -join ','
    $server = Start-Process -FilePath $ollamaExe -ArgumentList 'serve' -WindowStyle Hidden -PassThru
    $ready = $false
    for ($attempt = 0; $attempt -lt 20; $attempt++) {
        if ($server.HasExited) {
            throw 'The Ollama download service exited early.'
        }
        try {
            $null = Invoke-RestMethod -Uri "$origin/api/version" -TimeoutSec 1
            $ready = $true
            break
        } catch {
            Start-Sleep -Milliseconds 500
        }
    }
    if (-not $ready) {
        throw 'Timed out waiting for the Ollama download service.'
    }
    & $ollamaExe pull 'qwen3-embedding:4b-q4_K_M'
    if ($LASTEXITCODE -ne 0) {
        throw 'Model download failed. Run the -Model step again to retry.'
    }
    Write-Host "Model files saved under: $modelPath"
} finally {
    if ($server -and -not $server.HasExited) {
        Stop-Process -InputObject $server -ErrorAction SilentlyContinue
    }
    $env:OLLAMA_HOST = $savedHost
    $env:OLLAMA_MODELS = $savedModels
    $env:NO_PROXY = $savedNoProxy
}
