[CmdletBinding()]
param(
    [string]$Distro = "Ubuntu",
    [ValidateRange(1, 65535)]
    [int]$Port = 3000,
    [ValidateRange(10, 300)]
    [int]$StartupTimeoutSec = 90
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Test-IsAdministrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = [Security.Principal.WindowsPrincipal]::new($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Invoke-WslCommand {
    param([Parameter(Mandatory = $true)][string[]]$Arguments)

    # Some WSL builds write a harmless NAT warning to stderr. Keep stdout and
    # the native exit code authoritative without turning that warning into a
    # terminating PowerShell error.
    $savedPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = "Continue"
        $output = & wsl.exe @Arguments 2>$null
        $exitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $savedPreference
    }

    if ($exitCode -ne 0) {
        throw "wsl.exe failed with exit code $exitCode"
    }
    return @($output)
}

function Get-WslIPv4 {
    param([Parameter(Mandatory = $true)][string]$Name)

    $raw = Invoke-WslCommand -Arguments @("-d", $Name, "--", "hostname", "-I")
    foreach ($candidate in (($raw -join " ") -split "\s+")) {
        if (-not $candidate) {
            continue
        }
        $parsed = $null
        if ([Net.IPAddress]::TryParse($candidate, [ref]$parsed) -and
            $parsed.AddressFamily -eq [Net.Sockets.AddressFamily]::InterNetwork -and
            -not [Net.IPAddress]::IsLoopback($parsed)) {
            return $parsed.IPAddressToString
        }
    }
    throw "No IPv4 address found for WSL distro '$Name'"
}

function Test-TcpPort {
    param(
        [Parameter(Mandatory = $true)][string]$HostName,
        [Parameter(Mandatory = $true)][int]$TargetPort,
        [int]$TimeoutMs = 1000
    )

    $client = [Net.Sockets.TcpClient]::new()
    try {
        $task = $client.ConnectAsync($HostName, $TargetPort)
        return $task.Wait($TimeoutMs) -and $client.Connected
    }
    catch {
        return $false
    }
    finally {
        $client.Dispose()
    }
}

function Get-PortProxyTarget {
    param(
        [Parameter(Mandatory = $true)][string]$ListenAddress,
        [Parameter(Mandatory = $true)][int]$ListenPort
    )

    $rows = & netsh.exe interface portproxy show v4tov4
    if ($LASTEXITCODE -ne 0) {
        throw "Unable to read the Windows portproxy table"
    }
    foreach ($line in $rows) {
        if ($line -match '^\s*(\S+)\s+(\d+)\s+(\S+)\s+(\d+)\s*$' -and
            $Matches[1] -eq $ListenAddress -and [int]$Matches[2] -eq $ListenPort) {
            return [pscustomobject]@{
                Address = $Matches[3]
                Port = [int]$Matches[4]
            }
        }
    }
    return $null
}

function Set-PortProxyTarget {
    param(
        [Parameter(Mandatory = $true)][string]$ListenAddress,
        [Parameter(Mandatory = $true)][int]$ListenPort,
        [Parameter(Mandatory = $true)][string]$ConnectAddress,
        [Parameter(Mandatory = $true)][int]$ConnectPort
    )

    $previous = Get-PortProxyTarget -ListenAddress $ListenAddress -ListenPort $ListenPort
    if ($previous -and $previous.Address -eq $ConnectAddress -and $previous.Port -eq $ConnectPort) {
        return $false
    }

    & netsh.exe interface portproxy delete v4tov4 `
        listenaddress=$ListenAddress listenport=$ListenPort protocol=tcp 2>$null | Out-Null

    & netsh.exe interface portproxy add v4tov4 `
        listenaddress=$ListenAddress listenport=$ListenPort `
        connectaddress=$ConnectAddress connectport=$ConnectPort protocol=tcp | Out-Null
    if ($LASTEXITCODE -eq 0) {
        return $true
    }

    if ($previous) {
        & netsh.exe interface portproxy add v4tov4 `
            listenaddress=$ListenAddress listenport=$ListenPort `
            connectaddress=$($previous.Address) connectport=$($previous.Port) protocol=tcp | Out-Null
    }
    throw "Unable to update portproxy for ${ListenAddress}:$ListenPort"
}

if (-not (Test-IsAdministrator)) {
    throw "Administrator privileges are required to update Windows portproxy"
}

Invoke-WslCommand -Arguments @("-d", $Distro, "--", "/bin/true") | Out-Null

$deadline = [DateTime]::UtcNow.AddSeconds($StartupTimeoutSec)
$wslIPv4 = $null
do {
    try {
        $wslIPv4 = Get-WslIPv4 -Name $Distro
    }
    catch {
        $wslIPv4 = $null
    }
    if ($wslIPv4 -and (Test-TcpPort -HostName $wslIPv4 -TargetPort $Port)) {
        break
    }
    Start-Sleep -Seconds 2
} while ([DateTime]::UtcNow -lt $deadline)

if (-not $wslIPv4 -or -not (Test-TcpPort -HostName $wslIPv4 -TargetPort $Port)) {
    throw "Gitea is not reachable at ${wslIPv4}:$Port within $StartupTimeoutSec seconds"
}

$changed = Set-PortProxyTarget `
    -ListenAddress "127.0.0.1" `
    -ListenPort $Port `
    -ConnectAddress $wslIPv4 `
    -ConnectPort $Port

$healthUri = "http://127.0.0.1:$Port/api/v1/version"
do {
    try {
        $response = Invoke-WebRequest -UseBasicParsing -Uri $healthUri -TimeoutSec 3
        if ($response.StatusCode -eq 200) {
            Write-Output "Gitea portproxy ready: 127.0.0.1:$Port -> ${wslIPv4}:$Port changed=$changed"
            exit 0
        }
    }
    catch {
        Start-Sleep -Seconds 2
    }
} while ([DateTime]::UtcNow -lt $deadline)

throw "Gitea health check failed: $healthUri"
