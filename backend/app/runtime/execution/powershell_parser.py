from __future__ import annotations


# This fixed program only parses command text received over stdin. It never evaluates it.
PARSER_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$utf8 = [System.Text.UTF8Encoding]::new($false, $true)
$stdin = [System.IO.StreamReader]::new(
    [Console]::OpenStandardInput(),
    $utf8,
    $false,
    1024,
    $true
)
try {
    $source = $stdin.ReadToEnd()
}
finally {
    $stdin.Dispose()
}
$tokens = $null
$parseErrors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseInput(
    $source,
    [ref]$tokens,
    [ref]$parseErrors
)
$staticVariables = @{}
$ambiguousVariables = [System.Collections.Generic.HashSet[string]]::new(
    [System.StringComparer]::OrdinalIgnoreCase
)
$currentCommandStart = [int]::MaxValue

function Convert-Element($element) {
    $value = $null
    $static = $false
    $parameterName = $null
    if ($element -is [System.Management.Automation.Language.StringConstantExpressionAst]) {
        $value = $element.Value
        $static = $true
    }
    elseif ($element -is [System.Management.Automation.Language.ExpandableStringExpressionAst]) {
        if ($element.NestedExpressions.Count -eq 0) {
            $value = $element.Value
            $static = $true
        }
    }
    elseif ($element -is [System.Management.Automation.Language.ConstantExpressionAst]) {
        $value = [string]$element.Value
        $static = $true
    }
    elseif ($element -is [System.Management.Automation.Language.VariableExpressionAst]) {
        $name = $element.VariablePath.UserPath.ToLowerInvariant()
        if ($name -in @('null', 'true', 'false')) {
            $value = '$' + $name
            $static = $true
        }
        elseif (
            $staticVariables.ContainsKey($name) -and
            $staticVariables[$name].start -lt $currentCommandStart
        ) {
            $value = $staticVariables[$name].value
            $static = $true
        }
    }
    elseif ($element -is [System.Management.Automation.Language.ArrayLiteralAst]) {
        $items = @($element.Elements | ForEach-Object { Convert-Element $_ })
        if (($items | Where-Object { -not $_.static }).Count -eq 0) {
            $value = ($items | ForEach-Object { $_.value }) -join ','
            $static = $true
        }
    }
    elseif ($element -is [System.Management.Automation.Language.CommandParameterAst]) {
        $parameterName = $element.ParameterName
        if ($null -ne $element.Argument) {
            $converted = Convert-Element $element.Argument
            $value = $converted.value
            $static = $converted.static
        }
        else {
            $value = $element.Extent.Text
            $static = $true
        }
    }
    [pscustomobject]@{
        kind = $element.GetType().Name
        text = $element.Extent.Text
        value = $value
        static = $static
        parameter_name = $parameterName
    }
}

function Convert-AssignmentValue($right) {
    if ($right -is [System.Management.Automation.Language.CommandExpressionAst]) {
        return Convert-Element $right.Expression
    }
    if (
        $right -is [System.Management.Automation.Language.PipelineAst] -and
        $right.PipelineElements.Count -eq 1 -and
        $right.PipelineElements[0] -is [System.Management.Automation.Language.CommandExpressionAst]
    ) {
        return Convert-Element $right.PipelineElements[0].Expression
    }
    return Convert-Element $right
}

$assignments = @(
    $ast.FindAll(
        { param($node) $node -is [System.Management.Automation.Language.AssignmentStatementAst] },
        $true
    ) | Sort-Object { $_.Extent.StartOffset }
)
foreach ($assignment in $assignments) {
    if ($assignment.Left -isnot [System.Management.Automation.Language.VariableExpressionAst]) {
        continue
    }
    $name = $assignment.Left.VariablePath.UserPath.ToLowerInvariant()
    $topLevel = (
        $assignment.Parent -is [System.Management.Automation.Language.NamedBlockAst] -and
        $assignment.Parent.Parent -is [System.Management.Automation.Language.ScriptBlockAst] -and
        $null -eq $assignment.Parent.Parent.Parent
    )
    if (
        -not $topLevel -or
        $ambiguousVariables.Contains($name) -or
        $staticVariables.ContainsKey($name)
    ) {
        $staticVariables.Remove($name)
        [void]$ambiguousVariables.Add($name)
        continue
    }
    $currentCommandStart = $assignment.Extent.StartOffset
    $converted = Convert-AssignmentValue $assignment.Right
    if ($converted.static) {
        $staticVariables[$name] = [pscustomobject]@{
            value = $converted.value
            start = $assignment.Extent.StartOffset
        }
    }
    else {
        [void]$ambiguousVariables.Add($name)
    }
}

$commands = @(
    $ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.CommandAst] }, $true) |
        ForEach-Object {
            $command = $_
            $currentCommandStart = $command.Extent.StartOffset
            $ancestors = @()
            $parent = $command.Parent
            while ($null -ne $parent -and $ancestors.Count -lt 24) {
                $ancestors += $parent.GetType().Name
                $parent = $parent.Parent
            }
            $redirections = @(
                $command.Redirections | ForEach-Object {
                    $location = $null
                    $static = $false
                    $fromStream = $null
                    $toStream = $null
                    if ($_ -is [System.Management.Automation.Language.FileRedirectionAst]) {
                        $converted = Convert-Element $_.Location
                        $location = $converted.value
                        $static = $converted.static
                    }
                    elseif ($_ -is [System.Management.Automation.Language.MergingRedirectionAst]) {
                        $fromStream = [int]$_.FromStream
                        $toStream = [int]$_.ToStream
                    }
                    [pscustomobject]@{
                        kind = $_.GetType().Name
                        text = $_.Extent.Text
                        location = $location
                        static = $static
                        from_stream = $fromStream
                        to_stream = $toStream
                    }
                }
            )
            [pscustomobject]@{
                text = $command.Extent.Text
                start = $command.Extent.StartOffset
                end = $command.Extent.EndOffset
                name = $command.GetCommandName()
                invocation_operator = [string]$command.InvocationOperator
                ancestors = $ancestors
                elements = @($command.CommandElements | ForEach-Object { Convert-Element $_ })
                redirections = $redirections
            }
        }
)

$connectors = @(
    $tokens | Where-Object {
        [string]$_.Kind -in @('Pipe', 'AndAnd', 'OrOr', 'Semi', 'NewLine', 'Ampersand')
    } | ForEach-Object {
        [pscustomobject]@{
            kind = [string]$_.Kind
            text = $_.Text
            start = $_.Extent.StartOffset
            end = $_.Extent.EndOffset
        }
    }
)

$backgroundPipelines = @(
    $ast.FindAll(
        { param($node) $node -is [System.Management.Automation.Language.PipelineAst] -and $node.Background },
        $true
    ) | ForEach-Object {
        [pscustomobject]@{
            text = $_.Extent.Text
            start = $_.Extent.StartOffset
            end = $_.Extent.EndOffset
        }
    }
)

$errors = @(
    $parseErrors | ForEach-Object {
        [pscustomobject]@{
            message = $_.Message
            start = $_.Extent.StartOffset
            end = $_.Extent.EndOffset
        }
    }
)

$json = [pscustomobject]@{
    version = $PSVersionTable.PSVersion.ToString()
    commands = $commands
    connectors = $connectors
    background_pipelines = $backgroundPipelines
    errors = $errors
} | ConvertTo-Json -Depth 10 -Compress

$stdout = [System.IO.StreamWriter]::new(
    [Console]::OpenStandardOutput(),
    $utf8,
    1024,
    $true
)
try {
    $stdout.Write($json)
    $stdout.Flush()
}
finally {
    $stdout.Dispose()
}
"""
