param(
    [Parameter(Mandatory)]
    [string]$ReceiptPath
)

$ErrorActionPreference = 'Stop'
$stage = 'preflight'
$receipt = [ordered]@{
    package_url = 'https://persistent.oaistatic.com/codex-app-prod/ChatGPT-x64.msix'
    runner_session = [System.Diagnostics.Process]::GetCurrentProcess().SessionId
    package_sha256 = $null
    signature_status = $null
    package_name = $null
    package_version = $null
    publisher = $null
    application_id = $null
    package_process_seen = $false
    package_window_seen = $false
    blocker = $null
}

function Get-OfficialDownload([string]$Uri, [string]$Destination) {
    & curl.exe --fail --location --proto '=https' --retry 1 --connect-timeout 20 --max-time 300 --output $Destination -- $Uri
    if ($LASTEXITCODE -ne 0) {
        throw 'Could not download the official OpenAI package or offline license.'
    }
}

try {
    if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or
        $env:RUNNER_OS -ne 'Windows' -or $env:RUNNER_ARCH -ne 'X64') {
        throw 'A fresh GitHub-hosted Windows x64 runner is required.'
    }
    $principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'OpenAI offline MSIX provisioning requires administrator access on the runner.'
    }
    if (Get-AppxPackage -Name 'OpenAI.Codex') {
        throw 'OpenAI.Codex is already installed for the runner user.'
    }

    $stage = 'download'
    $packagePath = Join-Path $env:RUNNER_TEMP 'ChatGPT.msix'
    $licensePath = Join-Path $env:RUNNER_TEMP 'ChatGPT-License.xml'
    Get-OfficialDownload -Uri $receipt.package_url -Destination $packagePath
    Get-OfficialDownload -Uri 'https://persistent.oaistatic.com/codex-app-prod/ChatGPT-License.xml' -Destination $licensePath
    $receipt.package_sha256 = (Get-FileHash -LiteralPath $packagePath -Algorithm SHA256).Hash
    $receipt.signature_status = [string](Get-AuthenticodeSignature -LiteralPath $packagePath).Status
    if ($receipt.signature_status -ne 'Valid') {
        throw 'The official MSIX did not have a valid Authenticode signature.'
    }

    $stage = 'provision'
    Add-AppxProvisionedPackage -Online -PackagePath $packagePath -LicensePath $licensePath -Regions all | Out-Null

    $stage = 'register'
    $package = @(Get-AppxPackage -Name 'OpenAI.Codex')
    if ($package.Count -eq 0) {
        Add-AppxPackage -Path $packagePath
        $package = @(Get-AppxPackage -Name 'OpenAI.Codex')
    }
    if ($package.Count -ne 1 -or [string]::IsNullOrWhiteSpace($package[0].InstallLocation)) {
        throw "Expected one registered OpenAI.Codex package for the runner user, found $($package.Count)."
    }
    $package = $package[0]
    $receipt.package_name = $package.Name
    $receipt.package_version = [string]$package.Version
    $receipt.publisher = $package.Publisher

    $stage = 'resolve-app'
    $manifest = Get-AppxPackageManifest -Package $package.PackageFullName
    $apps = @($manifest.SelectNodes("//*[local-name()='Applications']/*[local-name()='Application']"))
    $desktop = @($apps | Where-Object { $_.Id -ceq 'App' -and $_.Executable -match '^app[/\\]ChatGPT\.exe$' })
    if ($desktop.Count -ne 1) {
        throw 'The official package did not expose the expected ChatGPT desktop entry.'
    }
    $receipt.application_id = $desktop[0].Id
    $aumid = "$($package.PackageFamilyName)!$($desktop[0].Id)"
    $installPrefix = $package.InstallLocation.TrimEnd('\') + '\'

    $stage = 'launch'
    Start-Process -FilePath explorer.exe -ArgumentList "shell:AppsFolder\$aumid" | Out-Null
    $deadline = (Get-Date).AddSeconds(90)
    do {
        Start-Sleep -Seconds 1
        foreach ($process in Get-Process -ErrorAction SilentlyContinue) {
            try {
                $path = $process.Path
                if ($path -and $path.StartsWith($installPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
                    $receipt.package_process_seen = $true
                    if ($process.MainWindowHandle -ne 0) {
                        $receipt.package_window_seen = $true
                        break
                    }
                }
            } catch {
                continue
            }
        }
    } while (-not $receipt.package_window_seen -and (Get-Date) -lt $deadline)
    if (-not $receipt.package_window_seen) {
        throw 'No package-owned top-level desktop window was observed within 90 seconds.'
    }
    $stage = 'complete'
} catch {
    $receipt.blocker = $_.Exception.Message
} finally {
    $receipt.stage = $stage
    $receipt | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $ReceiptPath -Encoding UTF8
    $receipt | ConvertTo-Json -Depth 4 | Write-Output
}

if (-not $receipt.package_window_seen) {
    exit 1
}
