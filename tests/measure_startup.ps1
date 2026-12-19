# Run with Windows PowerShell 5.1 and a trusted standalone build.
# Uses an isolated directory. No install, shortcuts or changes to the app cache.
param(
    [Parameter(Mandatory)][string]$Exe,
    [Parameter(Mandatory)][string]$NewDirectory,
    [ValidateRange(1, 50)][int]$Repeats = 5
)
$ErrorActionPreference = 'Stop'
if ($PSVersionTable.PSEdition -ne 'Desktop') {
    throw 'Use powershell.exe for the .NET Framework launcher.'
}
$path = (Resolve-Path -LiteralPath $Exe).ProviderPath
$base = (New-Item -ItemType Directory -Path $NewDirectory).FullName
$folder = Join-Path $base 'bundle'
$launcher = [Reflection.Assembly]::LoadFile($path).GetType('Standalone', $true)
$restore = $launcher.GetMethod('Restore', [Reflection.BindingFlags]'Static,NonPublic')

function Measure-RiftDeskStartup([string]$Run) {
    $verify = Measure-Command { $restore.Invoke($null, @("$folder", $null)) }
    $desktop = Measure-Command {
        & "$folder\runtime\python.exe" -I -B -X utf8 "$folder\RiftDesk.pyw" --smoke-ui --output "$base\output" --scratch "$base\scratch"
        if ($LASTEXITCODE) { throw "Window construction failed on $Run" }
    }
    [pscustomobject]@{
        Run = $Run
        VerifyOrExtractMs = [int]$verify.TotalMilliseconds
        DesktopMs = [int]$desktop.TotalMilliseconds
        CombinedMs = [int]($verify + $desktop).TotalMilliseconds
    }
}

$previous = @{}
try {
    foreach ($name in 'PATH', 'TK_LIBRARY', 'TCL_LIBRARY', 'RIFTDESK_PORTABLE_EXE') {
        $previous[$name] = [Environment]::GetEnvironmentVariable($name)
    }
    $env:TCL_LIBRARY = "$folder\runtime\tcl\tcl8.6"
    $env:TK_LIBRARY = "$folder\runtime\tcl\tk8.6"
    $env:PATH = "$folder\bin;$env:SystemRoot\System32"
    $env:RIFTDESK_PORTABLE_EXE = $path
    Measure-RiftDeskStartup 'First'
    foreach ($i in 1..$Repeats) { Measure-RiftDeskStartup "Warm $i" }

    # A same-size change must still cause a repair on the next launch.
    $file = Join-Path $folder 'VERSION'
    $expected = (Get-FileHash -LiteralPath $file).Hash
    $data = [IO.File]::ReadAllBytes($file)
    $data[0] = $data[0] -bxor 1
    [IO.File]::WriteAllBytes($file, $data)
    Measure-RiftDeskStartup 'Repair'
    if ((Get-FileHash -LiteralPath $file).Hash -ne $expected) {
        throw 'The launcher failed to repair a modified file.'
    }
} finally {
    foreach ($key in $previous.Keys) {
        [Environment]::SetEnvironmentVariable($key, $previous[$key])
    }
}
