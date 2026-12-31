# WorkPal Windows isolated release entry.
# Automatically uses a commercial Windows code-signing certificate when available
# (strict mode). When no certificate is installed and neither -RequireCodeSigning
# nor -SigningCertificateThumbprint is specified, emits a prominent warning and
# proceeds in advisory (unsigned-EXE) mode while still enforcing Ed25519 metadata
# signing and PE native version consistency.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("personal", "enterprise")]
    [string]$Edition,
    [Parameter(Mandatory = $true)]
    [int]$BuildNo,
    [Parameter(Mandatory = $true)]
    [string]$AppId,
    [string]$DisplayVersion = "",
    [string]$SigningCertificateThumbprint = "",
    [switch]$RequireCodeSigning,
    [string]$TimestampUrl = "http://time.certum.pl",
    [string]$ReleaseSigningKey = "",
    [string]$ReleaseKeyId = "workpal-release-v1",
    [string]$ReleaseSigner = "WorkPal Release",
    [string]$TrustDomain = "workpal-production",
    [string]$ExpectedPublisher = "",
    [string]$ApiBaseUrl = "",
    [string]$PortalUrl = "",
    [string]$TufMetadataBaseUrl = "",
    [switch]$AutoUpdateEnabled,
    [string]$SourceRef = "",
    [string]$OutDir = "",
    [string]$GenesisEnvConfigPath = "",
    [switch]$ReuseBackend
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

if ($BuildNo -le 0) {
    throw "BuildNo must be a positive integer."
}

# --- Code-signing certificate discovery (auto-strict when present, advisory warning when absent) ---
$SigningCertificate = $null
$RequestedThumbprint = $SigningCertificateThumbprint
if ([string]::IsNullOrWhiteSpace($RequestedThumbprint)) {
    $RequestedThumbprint = $env:WORKSWARM_SIGNING_CERTIFICATE_THUMBPRINT
}
if (-not [string]::IsNullOrWhiteSpace($RequestedThumbprint)) {
    $RequestedThumbprint = ($RequestedThumbprint -replace '\s', '').ToUpperInvariant()
    $SigningCertificate = Get-Item -LiteralPath "Cert:\CurrentUser\My\$RequestedThumbprint" -ErrorAction SilentlyContinue
    if (-not $SigningCertificate) {
        throw "Configured code-signing certificate '$RequestedThumbprint' is not available in Cert:\CurrentUser\My."
    }
} else {
    $Now = Get-Date
    $Candidates = @(
        Get-ChildItem Cert:\CurrentUser\My -CodeSigningCert -ErrorAction SilentlyContinue |
            Where-Object { $_.HasPrivateKey -and ($Now -ge $_.NotBefore) -and ($Now -le $_.NotAfter) }
    )
    if ($Candidates.Count -eq 0) {
        if ($RequireCodeSigning) {
            throw "A release code-signing certificate is required (-RequireCodeSigning). Formal WorkPal packaging is refused without a real signing certificate; use build-win.bat for isolated local test builds."
        }
        Write-Warning "[WorkPal Release] No Windows commercial code-signing certificate found in Cert:\CurrentUser\My. Continuing in advisory (unsigned EXE) mode: Ed25519/TUF integrity checks remain enforced, while end users may see Windows SmartScreen prompts until a certificate is purchased."
    } elseif ($Candidates.Count -gt 1) {
        throw "Multiple code-signing certificates are available. Pass -SigningCertificateThumbprint or set WORKSWARM_SIGNING_CERTIFICATE_THUMBPRINT."
    } else {
        $SigningCertificate = $Candidates[0]
    }
}

$HasCodeSigningCert = $null -ne $SigningCertificate
if ($HasCodeSigningCert) {
    if (-not $SigningCertificate.HasPrivateKey) {
        throw "Code-signing certificate '$($SigningCertificate.Thumbprint)' does not expose a private key."
    }
    if ((Get-Date) -lt $SigningCertificate.NotBefore -or (Get-Date) -gt $SigningCertificate.NotAfter) {
        throw "Code-signing certificate '$($SigningCertificate.Thumbprint)' is outside its validity period."
    }
}

$KeyPath = $ReleaseSigningKey
if ([string]::IsNullOrWhiteSpace($KeyPath)) {
    $KeyPath = $env:WORKPAL_RELEASE_SIGNING_KEY
}
if ([string]::IsNullOrWhiteSpace($KeyPath) -or -not (Test-Path -LiteralPath $KeyPath -PathType Leaf)) {
    throw "A release metadata signing key is required (WORKPAL_RELEASE_SIGNING_KEY). Formal WorkPal packaging is refused without it."
}
$ResolvedKeyPath = [System.IO.Path]::GetFullPath($KeyPath)
if ($ResolvedKeyPath -match '[\\/]tests[\\/]fixtures[\\/]') {
    throw "Test fixture signing keys cannot be used for production releases."
}

if ([string]::IsNullOrWhiteSpace($ExpectedPublisher)) {
    $ExpectedPublisher = $env:WORKPAL_EXPECTED_PUBLISHER
}
if ($HasCodeSigningCert -and [string]::IsNullOrWhiteSpace($ExpectedPublisher)) {
    $ExpectedPublisher = [string]$SigningCertificate.Subject
}
$CodeSigningMode = if ($HasCodeSigningCert) { "strict" } else { "advisory" }
if (-not $HasCodeSigningCert -and -not [string]::IsNullOrWhiteSpace($ExpectedPublisher)) {
    Write-Warning "[WorkPal Release] ExpectedPublisher '$ExpectedPublisher' was specified without a code-signing certificate; clearing expected_publisher for this advisory unsigned build."
    $ExpectedPublisher = ""
}

$Python = [System.IO.Path]::GetFullPath((Join-Path $ProjectRoot ".venv\Scripts\python.exe"))
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    throw "Release python not found: $Python"
}
if ([string]::IsNullOrWhiteSpace($DisplayVersion)) {
    $DisplayVersion = (& $Python -B (Join-Path $ProjectRoot "scripts\build_config.py") --version).Trim()
}

$TargetKey = "wp-$Edition-win-x64-user-exe"
$ReleaseDir = $OutDir
if ([string]::IsNullOrWhiteSpace($ReleaseDir)) {
    $ReleaseDir = Join-Path $ProjectRoot "dist\workpal-release\$Edition\win-x64-user-exe\build-$BuildNo"
} elseif (-not [System.IO.Path]::IsPathRooted($ReleaseDir)) {
    $ReleaseDir = Join-Path $ProjectRoot $ReleaseDir
}
New-Item -ItemType Directory -Path $ReleaseDir -Force | Out-Null

# 1. Derive and sign the install description before packaging.
$PrepareArgs = @(
    "-B", (Join-Path $ProjectRoot "scripts\workpal_release.py"),
    "prepare",
    "--edition", $Edition,
    "--target-key", $TargetKey,
    "--build-no", "$BuildNo",
    "--display-version", $DisplayVersion,
    "--app-id", $AppId,
    "--out-dir", $ReleaseDir,
    "--signing-key", $ResolvedKeyPath,
    "--key-id", $ReleaseKeyId,
    "--signer", $ReleaseSigner,
    "--trust-domain", $TrustDomain,
    "--code-signing-mode", $CodeSigningMode
)
if (-not [string]::IsNullOrWhiteSpace($ExpectedPublisher)) {
    $PrepareArgs += @("--expected-publisher", $ExpectedPublisher)
}
if (-not [string]::IsNullOrWhiteSpace($ApiBaseUrl)) {
    $PrepareArgs += @("--api-base-url", $ApiBaseUrl)
}
if (-not [string]::IsNullOrWhiteSpace($PortalUrl)) {
    $PrepareArgs += @("--portal-url", $PortalUrl)
}
if (-not [string]::IsNullOrWhiteSpace($TufMetadataBaseUrl)) {
    $PrepareArgs += @("--tuf-metadata-base-url", $TufMetadataBaseUrl)
}
if ($AutoUpdateEnabled) {
    $PrepareArgs += "--auto-update-enabled"
}
if (-not [string]::IsNullOrWhiteSpace($SourceRef)) {
    $PrepareArgs += @("--source-ref", $SourceRef)
}
& $Python @PrepareArgs | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "Install description preparation failed (exit code $LASTEXITCODE)."
}

$DescriptionPath = Join-Path $ReleaseDir "install-description.json"
$Description = Get-Content -LiteralPath $DescriptionPath -Raw -Encoding UTF8 | ConvertFrom-Json
$NativeVersion = [string]$Description.native_version

# 2. Package (and Authenticode-sign when a certificate is present) through the Windows build script.
$BuildArgs = @(
    "-NoProfile", "-ExecutionPolicy", "Bypass",
    "-File", (Join-Path $ProjectRoot "scripts\build-electron-exe.ps1"),
    "-WorkpalDisplayVersion", $DisplayVersion,
    "-WorkpalNativeVersion", $NativeVersion,
    "-WorkpalInstallDescriptionDir", $ReleaseDir,
    "-WorkpalAppId", $AppId
)
if ($ReuseBackend) {
    $BuildArgs += "-ReuseBackend"
}
$ResolvedGenesisEnvConfig = $GenesisEnvConfigPath
if ([string]::IsNullOrWhiteSpace($ResolvedGenesisEnvConfig)) {
    $ResolvedGenesisEnvConfig = $env:GENESIS_ENV_CONFIG_PATH
}
if (-not [string]::IsNullOrWhiteSpace($ResolvedGenesisEnvConfig)) {
    $BuildArgs += @("-GenesisEnvConfigPath", $ResolvedGenesisEnvConfig)
}
if ($HasCodeSigningCert) {
    $BuildArgs += @(
        "-RequireSigning",
        "-SigningCertificateThumbprint", $SigningCertificate.Thumbprint,
        "-TimestampUrl", $TimestampUrl
    )
} else {
    $BuildArgs += "-NoSign"
}
$Shell = "powershell"
$Pwsh = Get-Command pwsh -ErrorAction SilentlyContinue
if ($Pwsh) { $Shell = $Pwsh.Source }
& $Shell @BuildArgs
if ($LASTEXITCODE -ne 0) {
    throw "Windows package build failed (exit code $LASTEXITCODE)."
}

$BuildConfigJson = & $Python -B (Join-Path $ProjectRoot "scripts\build_config.py") --emit-json
$BuildConfig = $BuildConfigJson | ConvertFrom-Json
$ExpectedSetupFilename = [string]$BuildConfig.display_name + "-" + $DisplayVersion + "-windows.exe"
$InstallerPath = Join-Path $ProjectRoot ("dist\" + $ExpectedSetupFilename)
if (-not (Test-Path -LiteralPath $InstallerPath -PathType Leaf)) {
    throw "Expected installer was not produced: $InstallerPath"
}

$ShellExe = Join-Path $ProjectRoot ("dist\" + [string]$BuildConfig.display_name + "-Electron\" + [string]$BuildConfig.display_name + ".exe")
if (-not (Test-Path -LiteralPath $ShellExe -PathType Leaf)) {
    throw "Expected shell executable was not produced: $ShellExe"
}

# 3. Always verify PE native version; verify Authenticode signature strictly when a certificate is present.
$ShellVersionInfo = (Get-Item -LiteralPath $ShellExe).VersionInfo
if (([string]$ShellVersionInfo.FileVersion).Trim() -ne $NativeVersion -or
    ([string]$ShellVersionInfo.ProductVersion).Trim() -ne $NativeVersion) {
    throw "Shell executable native version does not match the install description (expected $NativeVersion)."
}

$PublisherKind = "unsigned"
$PublisherSubject = "unsigned"
if ($HasCodeSigningCert) {
    $InstallerSignature = Get-AuthenticodeSignature -LiteralPath $InstallerPath
    if ($InstallerSignature.Status -ne "Valid" -or $null -eq $InstallerSignature.SignerCertificate) {
        throw "Final installer Authenticode signature is not valid: $($InstallerSignature.Status)"
    }
    if ($InstallerSignature.SignerCertificate.Thumbprint -ne $SigningCertificate.Thumbprint) {
        throw "Final installer publisher certificate mismatch."
    }
    if ($InstallerSignature.SignerCertificate.Subject -notlike "*$ExpectedPublisher*") {
        throw "Final installer publisher '$($InstallerSignature.SignerCertificate.Subject)' does not match expected publisher '$ExpectedPublisher'."
    }
    if ($null -eq $InstallerSignature.TimeStamperCertificate) {
        throw "Final installer signature has no timestamp."
    }
    $ShellSignature = Get-AuthenticodeSignature -LiteralPath $ShellExe
    if ($ShellSignature.Status -ne "Valid" -or $null -eq $ShellSignature.SignerCertificate -or
        $ShellSignature.SignerCertificate.Thumbprint -ne $SigningCertificate.Thumbprint) {
        throw "Shell executable Authenticode signature is not valid or uses an unexpected publisher."
    }
    $PublisherKind = "authenticode"
    $PublisherSubject = [string]$InstallerSignature.SignerCertificate.Subject
} else {
    Write-Warning "[WorkPal Release] Built unsigned Windows installer '$InstallerPath' (code_signing_mode=advisory). Upload with publisher_ref='unsigned' in Platform until a commercial certificate is installed."
}

# 4. Compute the final artifact digest and write the signed outer manifest.
$FinalizeArgs = @(
    "-B", (Join-Path $ProjectRoot "scripts\workpal_release.py"),
    "finalize",
    "--out-dir", $ReleaseDir,
    "--artifact", $InstallerPath,
    "--signing-key", $ResolvedKeyPath,
    "--key-id", $ReleaseKeyId,
    "--signer", $ReleaseSigner,
    "--publisher-kind", $PublisherKind,
    "--publisher-subject", $PublisherSubject
)
& $Python @FinalizeArgs | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "Release manifest finalization failed (exit code $LASTEXITCODE)."
}

& $Python -B (Join-Path $ProjectRoot "scripts\workpal_release.py") verify `
    --bundle $ReleaseDir --expected-target-key $TargetKey --expected-edition $Edition | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "Release bundle verification failed."
}

Write-Host "WorkPal release bundle ready ($CodeSigningMode): $ReleaseDir"
Get-ChildItem -LiteralPath $ReleaseDir | Select-Object -ExpandProperty Name
