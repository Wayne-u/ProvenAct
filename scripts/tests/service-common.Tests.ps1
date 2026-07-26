$script:ScriptsRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
. (Join-Path $script:ScriptsRoot "service-common.ps1")
. (Join-Path $script:ScriptsRoot "ollama-models.ps1")

Describe "managed process lifecycle" {
    BeforeEach {
        $script:TestLogDir = Join-Path $TestDrive "logs"
        New-Item -ItemType Directory -Path $script:TestLogDir -Force | Out-Null
    }

    It "writes managed Python service logs as UTF-8" {
        $scriptPath = Join-Path $TestDrive "unicode-error.py"
        @'
import sys
import time
time.sleep(0.5)
sys.stderr.write("中文错误日志\n")
'@ | Set-Content -LiteralPath $scriptPath -Encoding UTF8
        $process = Start-ManagedProcess `
            -Name "unicode-log" `
            -FilePath $Python `
            -ArgumentList @($scriptPath) `
            -WorkingDirectory $TestDrive `
            -MetadataDirectory $script:TestLogDir
        try {
            $process.WaitForExit()
            $content = Get-Content `
                -LiteralPath (Join-Path $script:TestLogDir "unicode-log.error.log") `
                -Raw `
                -Encoding UTF8
            $content | Should Match "中文错误日志"
        }
        finally {
            Stop-ManagedProcess -Name "unicode-log" -MetadataDirectory $script:TestLogDir
        }
    }

    It "stops only the process matching its recorded identity" {
        $name = "managed-test"
        $process = Start-ManagedProcess `
            -Name $name `
            -FilePath "powershell.exe" `
            -ArgumentList @("-NoProfile", "-Command", "Start-Sleep -Seconds 30") `
            -WorkingDirectory $TestDrive `
            -MetadataDirectory $script:TestLogDir
        try {
            (Test-Path (Get-ManagedProcessFile $name -MetadataDirectory $script:TestLogDir)) | Should Be $true
            Stop-ManagedProcess -Name $name -MetadataDirectory $script:TestLogDir
            (Get-Process -Id $process.Id -ErrorAction SilentlyContinue) | Should BeNullOrEmpty
            (Test-Path (Get-ManagedProcessFile $name -MetadataDirectory $script:TestLogDir)) | Should Be $false
        }
        finally {
            if (Get-Process -Id $process.Id -ErrorAction SilentlyContinue) {
                Stop-ProcessTree -RootProcessId $process.Id
            }
        }
    }

    It "rejects stale metadata without killing the reused PID" {
        $name = "stale-test"
        $process = Start-ManagedProcess `
            -Name $name `
            -FilePath "powershell.exe" `
            -ArgumentList @("-NoProfile", "-Command", "Start-Sleep -Seconds 30") `
            -WorkingDirectory $TestDrive `
            -MetadataDirectory $script:TestLogDir
        try {
            $path = Get-ManagedProcessFile $name -MetadataDirectory $script:TestLogDir
            $metadata = Get-Content -LiteralPath $path -Raw | ConvertFrom-Json
            $metadata.creation_filetime = "0"
            $metadata | ConvertTo-Json | Set-Content -LiteralPath $path -Encoding UTF8

            $threw = $false
            try { Stop-ManagedProcess -Name $name -MetadataDirectory $script:TestLogDir }
            catch { $threw = $true }
            $threw | Should Be $true
            (Get-Process -Id $process.Id -ErrorAction SilentlyContinue) | Should Not BeNullOrEmpty
        }
        finally {
            Stop-ProcessTree -RootProcessId $process.Id
            Remove-Item -LiteralPath (Get-ManagedProcessFile $name -MetadataDirectory $script:TestLogDir) -Force -ErrorAction SilentlyContinue
        }
    }

    It "rejects a root PID whose creation time changed before tree termination" {
        $process = Start-Process -FilePath "powershell.exe" `
            -ArgumentList @("-NoProfile", "-Command", "Start-Sleep -Seconds 30") `
            -WorkingDirectory $TestDrive `
            -WindowStyle Hidden `
            -PassThru
        try {
            $threw = $false
            try {
                Stop-ProcessTree `
                    -RootProcessId $process.Id `
                    -ExpectedRootCreationFiletime "0"
            }
            catch { $threw = $true }
            $threw | Should Be $true
            (Get-Process -Id $process.Id -ErrorAction SilentlyContinue) | Should Not BeNullOrEmpty
        }
        finally {
            Stop-ProcessTree -RootProcessId $process.Id
        }
    }

    It "reports an unrelated port listener without terminating it" {
        $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0)
        $listener.Start()
        try {
            $port = ([System.Net.IPEndPoint]$listener.LocalEndpoint).Port
            Start-Sleep -Milliseconds 100
            $threw = $false
            try { Assert-PortAvailable -Port $port }
            catch { $threw = $true }
            $threw | Should Be $true
            $listener.Server.IsBound | Should Be $true
        }
        finally {
            $listener.Stop()
        }
    }

    It "restarts the same managed service before checking its port" {
        $probe = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0)
        $probe.Start()
        $port = ([System.Net.IPEndPoint]$probe.LocalEndpoint).Port
        $probe.Stop()
        $name = "managed-http-test"
        $first = Start-ManagedService `
            -Name $name `
            -FilePath $Python `
            -ArgumentList @("-m", "http.server", "$port", "--bind", "127.0.0.1") `
            -WorkingDirectory $TestDrive `
            -MetadataDirectory $script:TestLogDir `
            -Port $port
        try {
            $second = Start-ManagedService `
                -Name $name `
                -FilePath $Python `
                -ArgumentList @("-m", "http.server", "$port", "--bind", "127.0.0.1") `
                -WorkingDirectory $TestDrive `
                -MetadataDirectory $script:TestLogDir `
                -Port $port
            (Get-Process -Id $first.Id -ErrorAction SilentlyContinue) | Should BeNullOrEmpty
            (Get-Process -Id $second.Id -ErrorAction SilentlyContinue) | Should Not BeNullOrEmpty
        }
        finally {
            Stop-ManagedProcess -Name $name -MetadataDirectory $script:TestLogDir
        }
    }

    It "recovers the exact managed service after its metadata is lost" {
        $probe = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0)
        $probe.Start()
        $port = ([System.Net.IPEndPoint]$probe.LocalEndpoint).Port
        $probe.Stop()
        $name = "orphaned-http-test"
        $arguments = @("-m", "http.server", "$port", "--bind", "127.0.0.1")
        $first = Start-ManagedService `
            -Name $name `
            -FilePath $Python `
            -ArgumentList $arguments `
            -WorkingDirectory $TestDrive `
            -MetadataDirectory $script:TestLogDir `
            -Port $port
        Remove-Item -LiteralPath (
            Get-ManagedProcessFile $name -MetadataDirectory $script:TestLogDir
        ) -Force
        try {
            $second = Start-ManagedService `
                -Name $name `
                -FilePath $Python `
                -ArgumentList $arguments `
                -WorkingDirectory $TestDrive `
                -MetadataDirectory $script:TestLogDir `
                -Port $port
            (Get-Process -Id $first.Id -ErrorAction SilentlyContinue) | Should BeNullOrEmpty
            (Get-Process -Id $second.Id -ErrorAction SilentlyContinue) | Should Not BeNullOrEmpty
        }
        finally {
            Stop-ManagedProcess -Name $name -MetadataDirectory $script:TestLogDir
        }
    }

    It "uses the recorded creation time when metadata persistence fails" {
        $script:FailedMetadataStartTime = [DateTime]::UtcNow
        $expectedCreation = $script:FailedMetadataStartTime.ToFileTimeUtc().ToString()
        Mock Start-Process {
            [pscustomobject]@{
                Id = 4242
                StartTime = $script:FailedMetadataStartTime
            }
        }
        Mock Write-ManagedProcessMetadata { throw "metadata failed" }
        Mock Stop-ProcessTree {}

        $threw = $false
        try {
            Start-ManagedProcess `
                -Name "metadata-failure" `
                -FilePath "unused.exe" `
                -ArgumentList @("unused") `
                -WorkingDirectory $TestDrive `
                -MetadataDirectory $script:TestLogDir
        }
        catch { $threw = $true }

        $threw | Should Be $true
        Assert-MockCalled Stop-ProcessTree -Times 1 -Exactly -Scope It -ParameterFilter {
            $RootProcessId -eq 4242 -and $ExpectedRootCreationFiletime -ceq $expectedCreation
        }
    }
}

Describe "cleanup steps" {
    It "runs every cleanup action after an earlier action fails" {
        $script:CleanupTestCalls = [System.Collections.Generic.List[string]]::new()
        $message = $null
        try {
            Invoke-CleanupSteps -Steps @(
                @{
                    Label = "first"
                    Action = {
                        [void]$script:CleanupTestCalls.Add("first")
                        throw "failed"
                    }
                }
                @{
                    Label = "second"
                    Action = { [void]$script:CleanupTestCalls.Add("second") }
                }
            )
        }
        catch { $message = $_.Exception.Message }

        $message | Should Match "first: failed"
        $script:CleanupTestCalls.Count | Should Be 2
        $script:CleanupTestCalls[0] | Should Be "first"
        $script:CleanupTestCalls[1] | Should Be "second"
    }
}

Describe "local model leases" {
    BeforeEach {
        $script:TestLogDir = Join-Path $TestDrive "logs"
        New-Item -ItemType Directory -Path $script:TestLogDir -Force | Out-Null
        $script:TestLeaseFile = Join-Path $script:TestLogDir "local-model-leases.json"
    }

    It "rejects non-loopback model leases" {
        @{ version = 1; models = @(@{ host = "https://models.example.com"; model = "model" }) } |
            ConvertTo-Json -Depth 4 |
            Set-Content -LiteralPath $script:TestLeaseFile -Encoding UTF8

        $threw = $false
        try { Release-LocalModelLeases -LeasePath $script:TestLeaseFile }
        catch { $threw = $true }
        $threw | Should Be $true
        (Test-Path $script:TestLeaseFile) | Should Be $true
    }

    It "clears a lease when its local Ollama model is not running" {
        @{ version = 1; models = @(@{ host = "http://127.0.0.1:18997"; model = "unused:test" }) } |
            ConvertTo-Json -Depth 4 |
            Set-Content -LiteralPath $script:TestLeaseFile -Encoding UTF8

        Release-LocalModelLeases -LeasePath $script:TestLeaseFile

        (Test-Path $script:TestLeaseFile) | Should Be $false
    }
}

Describe "service script safety" {
    It "fails when Ollama is unavailable without killing unrelated processes" {
        $source = Get-Content (Join-Path $script:ScriptsRoot "ensure-ollama.ps1") -Raw
        $source | Should Not Match '(?m)\b(?:Start|Stop)-Process\b'
        $probe = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0)
        $probe.Start()
        $port = ([System.Net.IPEndPoint]$probe.LocalEndpoint).Port
        $probe.Stop()
        $unrelated = Start-Process -FilePath "powershell.exe" `
            -ArgumentList @("-NoProfile", "-Command", "Start-Sleep -Seconds 30") `
            -WorkingDirectory $TestDrive `
            -WindowStyle Hidden `
            -PassThru
        try {
            $threw = $false
            try {
                & (Join-Path $script:ScriptsRoot "ensure-ollama.ps1") `
                    -ApiBaseUrl "http://127.0.0.1:$port"
            }
            catch { $threw = $true }
            $threw | Should Be $true
            (Get-Process -Id $unrelated.Id -ErrorAction SilentlyContinue) | Should Not BeNullOrEmpty
        }
        finally {
            if (Get-Process -Id $unrelated.Id -ErrorAction SilentlyContinue) {
                Stop-ProcessTree -RootProcessId $unrelated.Id
            }
        }
    }

    It "rejects empty or non-ok startup health and cleans reranker in every mode" {
        $start = Get-Content (Join-Path $script:ScriptsRoot "start.ps1") -Raw
        $start | Should Not Match 'ensure-ollama\.ps1'
        $start | Should Match '\$null -eq \$health -or \$health\.status -ne "ok"'
        ([regex]::Matches($start, 'Invoke-RestMethod[^\r\n]+/api/health')).Count | Should Be 1
        $start | Should Match '(?s)Invoke-RestMethod.+catch\s*\{\s*\$health = \$null'
        foreach ($name in @("start.ps1", "dev.ps1", "start-public.ps1")) {
            $source = Get-Content (Join-Path $script:ScriptsRoot $name) -Raw
            $source | Should Match 'Stop-ManagedProcess -Name "reranker-worker"'
        }
        $dev = Get-Content (Join-Path $script:ScriptsRoot "dev.ps1") -Raw
        $dev | Should Match 'stop\.ps1"\) -Quiet'
        $start | Should Match 'stop\.ps1"\) -Quiet'

        $public = Get-Content (Join-Path $script:ScriptsRoot "start-public.ps1") -Raw
        $public | Should Match '\$Health = \$null'
        $public | Should Match '\$null -eq \$Health -or \$Health\.status -ne "ok"'
        $public | Should Match 'Invoke-CleanupSteps'
        $public | Should Match 'Release-LocalModelLeases'

        $stop = Get-Content (Join-Path $script:ScriptsRoot "stop.ps1") -Raw
        $stop | Should Match 'param\(\[switch\]\$Quiet\)'
        $stop | Should Match 'Invoke-CleanupSteps'
    }
}
