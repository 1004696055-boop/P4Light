# Use POPO's native Windows file-message contract; never output tokens, signed URLs or filenames.
param(
    [Parameter(Mandatory=$true)][string]$Source,
    [Parameter(Mandatory=$true)][string]$Node,
    [Parameter(Mandatory=$true)][string]$Cli,
    [ValidatePattern('\A(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}\z')][string]$ServiceDomain = 'example.invalid',
    [string]$TeamId
)
$ErrorActionPreference = 'Stop'
$recipientPattern = '\A([0-9]+|[a-zA-Z0-9_.-]+@(?:mesg\.)?corp\.' + [regex]::Escape($ServiceDomain) + ')\z'
if ($PSBoundParameters.ContainsKey('TeamId') -and $TeamId -notmatch $recipientPattern) { throw 'Invalid recipient' }
Import-Module (Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Utility\Microsoft.PowerShell.Utility.psd1')
$utf8 = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $utf8
$OutputEncoding = $utf8
$env:FORCE_COLOR = $null
function Invoke-Popo([string[]]$params) {
    $script:receipt = ''
    $ErrorActionPreference = 'Continue'
    $reply = & $Node $Cli popo @params 2>$null
    $ErrorActionPreference = 'Stop'
    if ($LASTEXITCODE -ne 0) { throw 'POPO CLI rejected the request' }
    $value = ($reply -join "`n") | ConvertFrom-Json
    if ($value.ok -ne $true) { throw 'Missing POPO receipt' }
    $script:receipt = $value.request_id
    while ($null -ne $value) {
        if (($null -ne $value.code -and $value.code -notin @('FABRIC_OK','200','0','1','OK','SUCCESS')) -or
            ($null -ne $value.status -and $value.status -notin @('1','200','ok','success')) -or
            ($value.success -eq $false) -or ($value.ok -eq $false)) { throw 'POPO service rejected the request' }
        if ($null -eq $value.data -or $value.data -isnot [pscustomobject]) { break }
        $value = $value.data
    }
    return $value
}
$stage = 'read'
$dir = Join-Path $env:TEMP ('p4light-popo-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $dir | Out-Null
try {
    $f = Get-Item -LiteralPath $Source
    if ($f.PSIsContainer -or ($f.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'Not a regular file' }
    $fsize = $f.Length
    $fhash = (Get-FileHash -LiteralPath $f.FullName -Algorithm MD5).Hash.ToLowerInvariant()
    $fnameFile = Join-Path $dir "popo_fname_$fhash.txt"
    $msgFile = Join-Path $dir "popo_msgParam_$fhash.json"
    [IO.File]::WriteAllText($fnameFile, $f.Name, $utf8)
    $stage = 'request-upload'
    $signed = Invoke-Popo @('message_s3_ufile_upload', "fsize=$fsize", "fhash=$fhash")
    $url = [string]$signed.url
    if (([uri]$url).Host -notlike ('*.' + $ServiceDomain) -or $url -notmatch '^https?://' -or $url -match '[\r\n"\\]' -or !$signed.objectKey -or !$signed.bucketName) { throw 'Invalid upload address' }
    $stage = 'upload'
    $http = ('url = "' + $url + '"') | curl.exe -q --progress-bar --stderr - --config - --max-time 1800 --output NUL -w '%{http_code}' -T $f.FullName |
        ForEach-Object {
            if ($_ -match '([0-9]+(?:\.[0-9]+)?)%\s*$') { [Console]::WriteLine('PROGRESS ' + $Matches[1]) }
            elseif ($_ -match '^\d{3}$') { $_ }
        }
    if ($LASTEXITCODE -ne 0 -or $http -ne '200') { $stage = "upload-http-$http"; throw 'Transfer failed' }
    $now = Get-Item -LiteralPath $Source
    if ($fsize -ne $now.Length -or $f.LastWriteTimeUtc -ne $now.LastWriteTimeUtc) { throw 'File changed' }
    $stage = 'register'
    $file = Invoke-Popo @('message_s3_ufile_upload_complete', "fsize=$fsize", "fhash=$fhash", "objectKey=$($signed.objectKey)", "fname=@text:$fnameFile", "bucketName=$($signed.bucketName)", 'clientType=3')
    if (!$file.ufid -or $null -eq $file.ftype) { throw 'Incomplete file receipt' }
    $body = [ordered]@{ fileID=[string]$file.ufid; md5=$fhash; format=$f.Extension.TrimStart('.'); artwork=''; size=[long]$fsize; type=3; externType=[int]$file.ftype; objectKey=$signed.objectKey; name=[IO.File]::ReadAllText($fnameFile,$utf8) }
    [IO.File]::WriteAllText($msgFile, ($body | ConvertTo-Json -Compress), $utf8)
    $stage = 'send'
    $target = if (!$TeamId) { @('message_send_filehelper') }
              elseif ($TeamId -match '^[0-9]+$') { @('message_send_team', "receiver=$TeamId") }
              else { @('message_send_p2p', "receiver=$TeamId") }
    $result = Invoke-Popo (@($target) + @("message=@text:$msgFile", 'msgType=3', 'source=AGENT'))
    Write-Output "SENT size=$fsize receipt=$receipt"
} catch {
    Write-Output "FAILED POPO $stage (line=$($_.InvocationInfo.ScriptLineNumber) $($_.Exception.GetType().Name) request=$receipt)"
    exit 1
} finally {
    if ($fnameFile) { Remove-Item -LiteralPath $fnameFile -ErrorAction SilentlyContinue }
    if ($msgFile) { Remove-Item -LiteralPath $msgFile -ErrorAction SilentlyContinue }
    [IO.Directory]::Delete($dir)
}
