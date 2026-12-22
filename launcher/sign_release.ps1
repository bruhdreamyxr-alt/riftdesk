# Maintainer-only offline signing. Private signing material remains non-exportable
# in the maintainer's Windows CNG key store. Never include it in a release.
param([Parameter(Mandatory=$true)][string]$SetupPath)
$ErrorActionPreference = 'Stop'
if (-not $IsWindows -or $PSVersionTable.PSVersion.Major -lt 7) { throw 'Use PowerShell 7+ on the authorized Windows signing computer.' }
if ($SetupPath -notmatch '^[A-Za-z]:[\\/]' -or $SetupPath.Substring(2).Contains(':')) { throw 'Use an absolute local fixed-drive path.' }
$full = [IO.Path]::GetFullPath($SetupPath)
$root = [IO.Path]::GetPathRoot($full)
if ([IO.DriveInfo]::new($root).DriveType -ne [IO.DriveType]::Fixed) { throw 'Signing requires a local fixed drive.' }
$walk=$root
foreach($part in $full.Substring($root.Length).Split([IO.Path]::DirectorySeparatorChar)) {
    $walk=Join-Path $walk $part
    if (([IO.File]::GetAttributes($walk) -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'Unexpected link in setup path.' }
}
$f = Get-Item -LiteralPath $full
if($f.PSIsContainer -or $f.Name -cne 'RiftDesk-Setup.exe' -or $f.Length -le 0 -or $f.Length -gt 32MB) { throw 'Expected the bounded official public setup executable.' }
$repoRoot=Split-Path -Parent $PSScriptRoot
$version=(Get-Content -LiteralPath (Join-Path $repoRoot 'VERSION') -Raw).Trim()
if($version -notmatch '^[1-9][0-9]*\.[0-9]+\.[0-9]+$'){throw 'Invalid release version.'}
$public=Get-Content -LiteralPath (Join-Path $repoRoot 'release-signing-public.json') -Raw | ConvertFrom-Json
if($public.algorithm -cne 'RSA-PKCS1-SHA256' -or $public.exponent -ne 65537 -or $public.modulus -cnotmatch '^[0-9a-f]{768}$' -or $public.key_id -cnotmatch '^[0-9a-f]{64}$'){throw 'Invalid project public verification key.'}
$manifestPath=Join-Path $f.DirectoryName 'RiftDesk-update.json'
$sigPath=Join-Path $f.DirectoryName 'RiftDesk-update.sig'
if(Test-Path -LiteralPath $manifestPath){throw 'Manifest exists; refusing to overwrite it.'}
if(Test-Path -LiteralPath $sigPath){throw 'Signature exists; refusing to overwrite it.'}
# Lock the exact setup for reading while hashing and checking its embedded version.
$stream=[IO.FileStream]::new($full,[IO.FileMode]::Open,[IO.FileAccess]::Read,[IO.FileShare]::Read)
try {
    if($stream.Length -ne $f.Length){throw 'Setup changed before signing.'}
    $sha=[Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($stream)).ToLowerInvariant()
    $stream.Position=0
    $zip=[IO.Compression.ZipArchive]::new($stream,[IO.Compression.ZipArchiveMode]::Read,$true)
    try {
        $entry=$zip.GetEntry('VERSION');$marker=$zip.GetEntry('public_setup.json')
        if($null -eq $entry -or $entry.Length -gt 64 -or $null -eq $marker -or $marker.Length -gt 16384){throw 'Not a public setup archive.'}
        $reader=[IO.StreamReader]::new($entry.Open());try{$embedded=$reader.ReadToEnd().Trim()}finally{$reader.Dispose()}
        if($embedded -cne $version){throw 'Setup VERSION does not match the project.'}
        $reader=[IO.StreamReader]::new($marker.Open());try{$setupMarker=$reader.ReadToEnd()|ConvertFrom-Json}finally{$reader.Dispose()}
        if($setupMarker.version -cne $version -or $setupMarker.schema -ne 1){throw 'Invalid public setup marker.'}
    }finally{$zip.Dispose()}
    $provider=[Security.Cryptography.CngProvider]::MicrosoftSoftwareKeyStorageProvider
    $key=[Security.Cryptography.CngKey]::Open('RiftDesk.ReleaseSigning.v1',$provider,[Security.Cryptography.CngKeyOpenOptions]::UserKey)
    try {
        if($key.ExportPolicy -ne [Security.Cryptography.CngExportPolicies]::None -or $key.KeyUsage -ne [Security.Cryptography.CngKeyUsages]::Signing){throw 'Unexpected key policy.'}
        $rsa=[Security.Cryptography.RSACng]::new($key)
        try {
            $p=$rsa.ExportParameters($false)
            $mod=[Convert]::ToHexString($p.Modulus).ToLowerInvariant()
            $id=[Convert]::ToHexString([Security.Cryptography.SHA256]::HashData([byte[]]($p.Modulus+$p.Exponent))).ToLowerInvariant()
            if($rsa.KeySize -ne 3072 -or $mod -cne $public.modulus -or $id -cne $public.key_id -or [Convert]::ToHexString($p.Exponent) -ne '010001'){throw 'Signing key does not match the pinned public key.'}
            # Canonical UTF-8 JSON: fixed ASCII fields alphabetically sorted; no newline.
            $fields=[ordered]@{asset='RiftDesk-Setup.exe';channel='stable';key_id=$id;repository='bruhdreamyxr-alt/riftdesk';schema=1;sha256=$sha;size=[long]$stream.Length;version=$version}
            $bytes=[Text.UTF8Encoding]::new($false).GetBytes(($fields|ConvertTo-Json -Compress))
            $sig=$rsa.SignData($bytes,[Security.Cryptography.HashAlgorithmName]::SHA256,[Security.Cryptography.RSASignaturePadding]::Pkcs1)
            if($sig.Length -ne 384 -or -not $rsa.VerifyData($bytes,$sig,[Security.Cryptography.HashAlgorithmName]::SHA256,[Security.Cryptography.RSASignaturePadding]::Pkcs1)){throw 'Signature self-verification failed.'}
            $created=$false
            try {
                $fs=[IO.FileStream]::new($manifestPath,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None);$created=$true;try{$fs.Write($bytes,0,$bytes.Length);$fs.Flush($true)}finally{$fs.Dispose()}
                $fs=[IO.FileStream]::new($sigPath,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None);try{$fs.Write($sig,0,$sig.Length);$fs.Flush($true)}finally{$fs.Dispose()}
            }catch{if($created){[IO.File]::Delete($manifestPath)};throw}
            Write-Output "Signed RiftDesk $version ($sha) with pinned public key $id."
        }finally{$rsa.Dispose()}
    }finally{$key.Dispose()}
}finally{$stream.Dispose()}