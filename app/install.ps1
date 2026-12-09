# 문서변환기 통합 설치: Python(없으면 프로그램 폴더 안에 자동 설치) → 두 변환 기능 → 프로그램 화면 → 바탕화면 바로가기
# 관리자 권한이 필요 없고, Windows 전체 설정(PATH 등)을 바꾸지 않습니다.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$Root = Split-Path -Parent $PSScriptRoot
$Log = Join-Path $Root '설치기록.log'
$PyVersion = '3.12.10'
$PyUrl = "https://www.python.org/ftp/python/$PyVersion/python-$PyVersion-amd64.exe"
$Private = Join-Path $Root '.python'
$Check = 'import sys,struct,venv,tkinter; assert sys.version_info>=(3,10) and struct.calcsize(''P'')==8; print(sys.executable)'
$Engines = @('PDF로 바꾸기', '한글로 바꾸기')
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
[Console]::OutputEncoding = [Text.Encoding]::UTF8

function Say([string]$Text, [string]$Color = 'Gray') {
    Write-Host $Text -ForegroundColor $Color
    Add-Content -Path $Log -Value ((Get-Date -Format 'yyyy-MM-dd HH:mm:ss ') + $Text) -Encoding UTF8
}

function Step([int]$Number, [string]$Text) {
    Write-Host ''
    Say "[$Number/4] $Text" 'Cyan'
}

# 조건에 맞는 python.exe 경로를 돌려준다(64비트, 3.10 이상, tkinter 포함).
function Probe([string]$Exe, [string[]]$Prefix = @()) {
    try {
        $out = & $Exe @Prefix -c $Check 2>$null
        if ($LASTEXITCODE -eq 0 -and $out) { return ($out | Select-Object -Last 1).Trim() }
    } catch { }
    return $null
}

function Find-Python {
    $local = Join-Path $Private 'python.exe'
    if (Test-Path $local) { $found = Probe $local; if ($found) { return $found } }
    # 검증된 버전(3.12/3.13)을 먼저 고른다.
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($v in @('-3.12', '-3.13', '-3.11', '-3.10', '-3')) {
            $found = Probe 'py' @($v); if ($found) { return $found }
        }
    }
    if (Get-Command python -ErrorAction SilentlyContinue) {
        $found = Probe 'python'; if ($found) { return $found }
    }
    foreach ($hive in @('HKCU:', 'HKLM:')) {
        $keys = Get-ChildItem "$hive\SOFTWARE\Python\PythonCore" -ErrorAction SilentlyContinue | Sort-Object PSChildName -Descending
        foreach ($key in $keys) {
            $exe = (Get-ItemProperty (Join-Path $key.PSPath 'InstallPath') -ErrorAction SilentlyContinue).ExecutablePath
            if ($exe -and (Test-Path $exe)) { $found = Probe $exe; if ($found) { return $found } }
        }
    }
    return $null
}

function Install-Python {
    $installer = Join-Path $env:TEMP "python-$PyVersion-amd64.exe"
    Say "Python $PyVersion 내려받는 중... (약 25MB)"
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    Invoke-WebRequest -Uri $PyUrl -OutFile $installer -UseBasicParsing
    # 내려받은 파일이 Python 재단의 정상 서명 파일인지 확인한다.
    $sig = Get-AuthenticodeSignature $installer
    if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notmatch 'Python Software Foundation') {
        Remove-Item $installer -Force -ErrorAction SilentlyContinue
        throw "내려받은 Python 설치 파일의 서명을 확인하지 못했습니다. ($($sig.Status))"
    }
    Say "Python 설치 중... (프로그램 폴더 안 .python, 1~3분)"
    $arguments = @('/quiet', 'InstallAllUsers=0', "TargetDir=`"$Private`"", 'PrependPath=0',
        'Include_launcher=0', 'InstallLauncherAllUsers=0', 'Include_test=0', 'Include_doc=0',
        'Shortcuts=0', 'AssociateFiles=0', 'Include_tcltk=1', 'Include_pip=1', 'CompileAll=0')
    $process = Start-Process -FilePath $installer -ArgumentList $arguments -Wait -PassThru
    Remove-Item $installer -Force -ErrorAction SilentlyContinue
    if ($process.ExitCode -ne 0) { throw "Python 설치 프로그램이 오류 코드 $($process.ExitCode)로 끝났습니다." }
}

try {
    Say '문서변환기 설치를 시작합니다.' 'White'
    if (-not [Environment]::Is64BitOperatingSystem) { throw '64비트 Windows가 필요합니다.' }

    Step 1 'Python 확인'
    $python = Find-Python
    if ($python) {
        Say "사용할 Python: $python"
    } else {
        Say 'PC에 쓸 수 있는 Python이 없어 자동으로 설치합니다. 인터넷 연결이 필요합니다.' 'Yellow'
        Install-Python
        $python = Find-Python
        if (-not $python) { throw 'Python 설치 후에도 실행 파일을 찾지 못했습니다.' }
        Say "설치 완료: $python"
    }

    Step 2 '변환 기능 설치 (처음에는 5~10분 걸릴 수 있어요)'
    $failed = @()
    foreach ($engine in $Engines) {
        Say "- $engine"
        & $python -u (Join-Path $Root "$engine\bootstrap.py") --install-only
        if ($LASTEXITCODE -ne 0) { $failed += $engine; Say "  $engine 설치 실패. 설치기록.log를 확인하세요." 'Red' }
    }
    if ($failed.Count -eq $Engines.Count) { throw '두 변환 기능 모두 설치하지 못했습니다.' }

    Step 3 '프로그램 화면 준비'
    $gui = Join-Path $Root 'PDF로 바꾸기\.venv\Scripts\python.exe'
    if (-not (Test-Path $gui)) { $gui = Join-Path $Root '한글로 바꾸기\.venv\Scripts\python.exe' }
    & $gui -m pip install --disable-pip-version-check --only-binary=:all: -q -r (Join-Path $PSScriptRoot 'requirements.txt')
    if ($LASTEXITCODE -ne 0) { Say '끌어다 놓기 기능 설치 실패. [파일 선택] 버튼으로 사용할 수 있어요.' 'Yellow' }

    Step 4 '바탕화면 바로가기 만들기'
    $pythonw = Join-Path (Split-Path $gui) 'pythonw.exe'
    $shell = New-Object -ComObject WScript.Shell
    $link = $shell.CreateShortcut((Join-Path ([Environment]::GetFolderPath('Desktop')) '문서변환기.lnk'))
    $link.TargetPath = $pythonw
    $link.Arguments = '"' + (Join-Path $PSScriptRoot 'main.pyw') + '"'
    $link.WorkingDirectory = $PSScriptRoot
    $icon = Join-Path $PSScriptRoot 'icon.ico'
    if (Test-Path $icon) { $link.IconLocation = $icon }
    $link.Description = '한글·Office ↔ PDF 변환'
    $link.Save()
    Say '바탕화면에 [문서변환기] 바로가기를 만들었습니다.'

    Write-Host ''
    if ($failed.Count) {
        Say ("일부 기능만 설치되었습니다. 실패: " + ($failed -join ', ')) 'Yellow'
    } else {
        Say '설치 완료! 바탕화면의 [문서변환기]를 실행하세요.' 'Green'
    }
    Start-Process -FilePath $pythonw -ArgumentList ('"' + (Join-Path $PSScriptRoot 'main.pyw') + '"') -WorkingDirectory $PSScriptRoot
    exit 0
} catch {
    Say ('설치 실패: ' + $_.Exception.Message) 'Red'
    Say '인터넷·보안 프로그램 설정을 확인한 뒤 설치.bat을 다시 실행하세요. 자세한 내용: 설치기록.log' 'Red'
    exit 1
}
