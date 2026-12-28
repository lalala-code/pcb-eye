<#
.SYNOPSIS
    One-command live demo runner for pcb-eye (AC-08 competition presentation).
.DESCRIPTION
    Executes the full real-board workflow on an isolated temp copy of `case-03-rev3-4layer`
    so `benchmarks/samples/` is never modified:
      1. Environment diagnostics (`pcb-eye doctor`)
      2. Full P0+P1 audit + Top-3 Set-of-Mark crops on 4-layer board & RA6E2 decoupling crop
      3. P1 R-Tree spatial neighborhood query + MER free-space search
      4. Silkscreen auto-fix Dry-Run (Before/After diff PNG) -> Apply + official validate-source.js
         differential check -> SHA-256 exact rollback verification
.PARAMETER OutDir
    Directory where demo outputs (audit report & PNG crops) are written. Default: out/demo
.PARAMETER OnlyWriteback
    Skip Steps 1-3 and run only the safe silkscreen writeback + rollback loop (Step 4).
#>
param(
    [string]$OutDir = "out/demo",
    [switch]$OnlyWriteback
)

$ErrorActionPreference = "Stop"

function Invoke-Step {
    param([string]$Title, [scriptblock]$Action)
    Write-Host ""
    Write-Host "==================================================================" -ForegroundColor Cyan
    Write-Host "  $Title" -ForegroundColor Cyan
    Write-Host "==================================================================" -ForegroundColor Cyan
    & $Action
    if ($LASTEXITCODE -ne 0) {
        throw "Step failed with exit code ${LASTEXITCODE}: $Title"
    }
}

$Case03 = "benchmarks/samples/case-03-rev3-4layer"
$Case02 = "benchmarks/samples/case-02-ra6e2-mcu"

if (-not (Test-Path $Case03)) {
    Write-Host "[INFO] Real benchmark boards not found; fetching official samples..." -ForegroundColor Yellow
    uv run python benchmarks/fetch_samples.py
    if ($LASTEXITCODE -ne 0) { throw "Failed to fetch official benchmark boards." }
}

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

if (-not $OnlyWriteback) {
    Invoke-Step "Step 1/4: Environment & Official Toolchain Diagnostics (pcb-eye doctor)" {
        uv run pcb-eye doctor
    }

    Invoke-Step "Step 2/4: Full P0+P1 Audit & Set-of-Mark Diagnostic Crops (4L 295-comp + 2L RA6E2)" {
        uv run pcb-eye audit $Case03 --all --out "$OutDir/case03_audit" --render-top 3
        if ($LASTEXITCODE -ne 0) { return }
        uv run pcb-eye render $Case02 --preset power_loop_audit --finding DEC-001 --size 960 --out "$OutDir/ra6e2_power_loop.png"
    }

    Invoke-Step "Step 3/4: P1 R-Tree Neighborhood Query & MER Collision-Free Placement Search" {
        uv run pcb-eye query $Case03 --x 50 --y -35 --radius 8
        if ($LASTEXITCODE -ne 0) { return }
        uv run pcb-eye free-space $Case03 --width 5 --height 4 --layer top
    }
}

Invoke-Step "Step 4/4: Silkscreen Auto-Fix Closed Loop (Dry-Run -> Apply + Official Validator -> SHA-256 Rollback)" {
    $SandboxDir = Join-Path $OutDir "sandbox_case03"
    if (Test-Path $SandboxDir) { Remove-Item -Recurse -Force $SandboxDir }
    Copy-Item -Recurse -Force $Case03 $SandboxDir

    $PcbFile = Join-Path $SandboxDir "pcb/PCB1.epcb2"
    $HashBefore = (Get-FileHash -Algorithm SHA256 $PcbFile).Hash
    Write-Host "[HASH BEFORE] $HashBefore" -ForegroundColor DarkGray

    Write-Host "`n--- 4a. Dry-Run Preview + Before/After Diff PNG ---" -ForegroundColor Yellow
    uv run pcb-eye fix-silkscreen $SandboxDir --dry-run --layer top --diff-out "$OutDir/silkscreen_before_after.png"
    if ($LASTEXITCODE -ne 0) { return }

    Write-Host "`n--- 4b. Apply Writeback + Snapshot Backup + Official validate-source.js Guardrail ---" -ForegroundColor Yellow
    uv run pcb-eye fix-silkscreen $SandboxDir --apply --layer top
    if ($LASTEXITCODE -ne 0) { return }

    $HashAfterApply = (Get-FileHash -Algorithm SHA256 $PcbFile).Hash
    Write-Host "[HASH AFTER APPLY] $HashAfterApply" -ForegroundColor DarkGray

    Write-Host "`n--- 4c. One-Click Rollback & SHA-256 Byte-Exact Restoration Check ---" -ForegroundColor Yellow
    uv run pcb-eye rollback $SandboxDir
    if ($LASTEXITCODE -ne 0) { return }

    $HashAfterRollback = (Get-FileHash -Algorithm SHA256 $PcbFile).Hash
    Write-Host "[HASH AFTER ROLLBACK] $HashAfterRollback" -ForegroundColor DarkGray
    if ($HashAfterRollback -ne $HashBefore) {
        throw "SHA-256 mismatch after rollback!"
    }
    Write-Host "[VERIFIED] Rollback SHA-256 matches original byte-for-byte!" -ForegroundColor Green
}

Write-Host ""
Write-Host "Demo completed! Inspect generated reports and PNGs in: $(Resolve-Path $OutDir)" -ForegroundColor Green
