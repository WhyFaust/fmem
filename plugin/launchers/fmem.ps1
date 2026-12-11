$ErrorActionPreference = 'Stop'
$root = if ($PSScriptRoot) { [IO.Path]::GetDirectoryName($PSScriptRoot) } else { $env:PLUGIN_ROOT }
if (!$root) { throw 'fmem: plugin root not found' }

function Test-Runtime([string] $File) {
    return [IO.File]::Exists($File) -and !([IO.File]::GetAttributes($File) -band [IO.FileAttributes]::ReparsePoint)
}

function Get-Sha256([string] $File) {
    $stream = [IO.File]::OpenRead($File)
    try {
        $hash = [Security.Cryptography.SHA256]::Create()
        try {
            return [BitConverter]::ToString($hash.ComputeHash($stream)).Replace('-', '').ToLowerInvariant()
        } finally { $hash.Dispose() }
    } finally { $stream.Dispose() }
}

$meta = [IO.Path]::Combine($root, '.codex-plugin', 'plugin.json')
$version = ([IO.File]::ReadAllText($meta) | ConvertFrom-Json).version
if ($version -cnotmatch '\A(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\z') { throw 'fmem: invalid plugin version' }
$architecture = $env:PROCESSOR_ARCHITEW6432
if (!$architecture) { $architecture = $env:PROCESSOR_ARCHITECTURE }
if ($architecture -cne 'AMD64') { throw 'fmem: unsupported Windows architecture' }
$target = 'x86_64-pc-windows-msvc'
$homePath = $env:CODEX_HOME
if (!$homePath) { $homePath = [IO.Path]::Combine($env:USERPROFILE, '.codex') }
$directory = [IO.Path]::GetFullPath([IO.Path]::Combine($homePath, 'fmem', "runtime\$version\$target"))
$binary = [IO.Path]::Combine($root, 'fmem.exe')
if (!(Test-Runtime $binary)) { $binary = [IO.Path]::Combine($directory, 'fmem.exe') }

function Install-Runtime {
    [void][IO.Directory]::CreateDirectory($directory)
    $staging = [IO.Path]::Combine($directory, '.download-' + [Guid]::NewGuid().ToString('N'))
    [void][IO.Directory]::CreateDirectory($staging)
    try {
        $curl = [IO.Path]::Combine($env:SystemRoot, 'System32', 'curl.exe')
        $asset = "fmem-$target.zip"
        $release = "https://github.com/WhyFaust/fmem/releases/download/v$version"
        $sums = [IO.Path]::Combine($staging, 'SHA256SUMS')
        $archive = [IO.Path]::Combine($staging, $asset)
        $temporary = [IO.Path]::Combine($staging, 'fmem.exe')
        $transfer = @('--proto', '=https', '--proto-redir', '=https', '--fail', '--silent', '--show-error', '--location', '--connect-timeout', '8', '--speed-limit', '1024', '--speed-time', '12')
        & $curl -q @transfer --max-time 20 --max-filesize 8192 "$release/SHA256SUMS" --output $sums
        if ($LASTEXITCODE -ne 0) { throw 'fmem: checksum download failed' }
        $pattern = '\A([0-9a-f]{64})  ' + [regex]::Escape($asset) + '\z'
        $lines = @([IO.File]::ReadAllLines($sums) | Where-Object { $_ -cmatch $pattern })
        if ($lines.Count -ne 1 -or $lines[0] -cnotmatch $pattern) { throw 'fmem: invalid archive checksum' }
        $expected = [regex]::Match($lines[0], $pattern).Groups[1].Value
        & $curl -q @transfer --max-time 120 --max-filesize 67108864 "$release/$asset" --output $archive
        if ($LASTEXITCODE -ne 0 -or (Get-Sha256 $archive) -cne $expected) { throw 'fmem: archive checksum mismatch or download failed' }

        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $zip = [IO.Compression.ZipFile]::OpenRead($archive)
        try {
            $entries = @($zip.Entries | Where-Object { $_.FullName -ceq 'fmem.exe' })
            if ($entries.Count -ne 1 -or $entries[0].Length -le 0 -or $entries[0].Length -gt 67108864) { throw 'fmem: invalid binary in archive' }
            [IO.Compression.ZipFileExtensions]::ExtractToFile($entries[0], $temporary)
        } finally { $zip.Dispose() }
        $installedVersion = & $temporary --version
        if ($LASTEXITCODE -ne 0 -or $installedVersion -cne "fmem $version") { throw 'fmem: binary version does not match the plugin' }
        try {
            [IO.File]::Move($temporary, $binary)
        } catch [IO.IOException] {
            if (!(Test-Runtime $binary)) { throw }
        }
    } finally {
        [IO.Directory]::Delete($staging, $true)
    }
}

if ($args.Count -eq 1 -and $args[0] -ceq '-RuntimePath') {
    if (Test-Runtime $binary) { $binary }
    return
}
$prepare = $args.Count -eq 1 -and $args[0] -ceq '-PrepareRuntime'
if ($prepare -and $binary -ceq [IO.Path]::Combine($directory, 'fmem.exe') -and (Test-Runtime $binary)) {
    $correct = $false
    try {
        $observed = & $binary --version 2>$null
        $correct = $LASTEXITCODE -eq 0 -and $observed -ceq "fmem $version"
    } catch {}
    if (!$correct) { [IO.File]::Delete($binary) }
}
if (!(Test-Runtime $binary)) { Install-Runtime }
if ($prepare) {
    $binary
    return
}
& $binary @args
exit $LASTEXITCODE
