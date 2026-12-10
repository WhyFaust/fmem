param([string] $EventName, [string] $EncodedWorkingDirectory)
$ErrorActionPreference = 'Stop'
try {
    if ($env:PLUGIN_ROOT) {
        $binary = [IO.Path]::Combine($env:PLUGIN_ROOT, 'fmem.exe')
        if (![IO.File]::Exists($binary) -or ([IO.File]::GetAttributes($binary) -band [IO.FileAttributes]::ReparsePoint)) {
            $launcher = [IO.Path]::Combine($env:PLUGIN_ROOT, 'launchers', 'fmem.ps1')
            $launch = [scriptblock]::Create([IO.File]::ReadAllText($launcher))
            $operation = if ($EventName -ceq 'SessionStart') { '-PrepareRuntime' } else { '-RuntimePath' }
            $binary = & $launch $operation
        }
        if ($binary -and $EventName -cne 'SessionStart') {
            $start = New-Object Diagnostics.ProcessStartInfo
            $start.FileName = $binary
            $start.WorkingDirectory = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($EncodedWorkingDirectory))
            $start.UseShellExecute = $false
            $start.Arguments = if ($EventName -ceq 'WorkerHook') {
                'codex worker-hook'
            } else {
                'codex hook ' + $EventName
            }
            $process = [Diagnostics.Process]::Start($start)
            try {
                $process.WaitForExit()
                if ($process.ExitCode -eq 0) { exit 0 }
            } finally { $process.Dispose() }
        }
        if ($EventName -ceq 'SessionStart' -and !$binary) { throw 'fmem: runtime not available' }
    }
} catch {
    if ($EventName -ceq 'SessionStart' -and $env:PLUGIN_ROOT) {
        $output = [Console]::OpenStandardOutput()
        $message = [IO.File]::ReadAllBytes([IO.Path]::Combine($env:PLUGIN_ROOT, 'hooks', 'runtime-unavailable.json'))
        $output.Write($message, 0, $message.Length)
        exit 0
    }
}
[Console]::WriteLine('{}')
