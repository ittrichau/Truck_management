param(
    [string]$SdkRoot = (Join-Path $PSScriptRoot '../.android-tools/sdk'),
    [string]$JavaHome = $env:JAVA_HOME
)
$ErrorActionPreference = 'Stop'
if (-not $JavaHome) {
    $JavaHome = Split-Path (Split-Path (Get-Command javac -ErrorAction Stop).Source)
}
$SdkRoot = [System.IO.Path]::GetFullPath($SdkRoot)
$JavaHome = [System.IO.Path]::GetFullPath($JavaHome)
$build = Join-Path $PSScriptRoot ('app/build/manual-' + [guid]::NewGuid().ToString('N'))
$tools = Join-Path $SdkRoot 'build-tools/35.0.0'
$platform = Join-Path $SdkRoot 'platforms/android-35/android.jar'
$outputDirectory = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../app/downloads'))
$outputApk = Join-Path $outputDirectory 'ql-xe-tai-android-test.apk'
$keyDirectory = Join-Path $PSScriptRoot '.build-home'
$keystore = Join-Path $keyDirectory 'test-signing.jks'
if (-not (Test-Path -LiteralPath $platform) -or -not (Test-Path -LiteralPath "$tools/aapt2.exe")) {
    throw 'Install SDK platforms;android-35 and build-tools;35.0.0, then pass -SdkRoot.'
}
function Invoke-AndroidTool {
    param([string]$Executable, [string[]]$Arguments)
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Android tool failed: $Executable (exit $LASTEXITCODE)" }
}
foreach ($directory in @($build, "$build/generated", "$build/classes", "$build/dex", $outputDirectory, $keyDirectory)) {
    New-Item -ItemType Directory -Force -Path $directory | Out-Null
}
# Give the standalone SDK linker the package normally supplied by the Gradle namespace.
[xml]$manifest = Get-Content -LiteralPath "$PSScriptRoot/app/src/main/AndroidManifest.xml" -Raw -Encoding UTF8
$manifest.manifest.SetAttribute('package', 'vn.truckmanagement.gpstest')
$manifest.manifest.application.SetAttribute('debuggable', 'http://schemas.android.com/apk/res/android', 'true') | Out-Null
$manifest.Save("$build/AndroidManifest.xml")
Invoke-AndroidTool "$tools/aapt2.exe" @('compile', '--dir', "$PSScriptRoot/app/src/main/res", '-o', "$build/resources.zip")
Invoke-AndroidTool "$tools/aapt2.exe" @('link', '-o', "$build/resources.apk", '--manifest', "$build/AndroidManifest.xml",
    '-I', $platform, '--java', "$build/generated", '--min-sdk-version', '26', '--target-sdk-version', '35',
    '--version-code', '1', '--version-name', '0.1.0-test', "$build/resources.zip")
$sources = @(Get-ChildItem -LiteralPath "$PSScriptRoot/app/src/main/java", "$build/generated" -Filter '*.java' -Recurse |
    ForEach-Object { $_.FullName })
Invoke-AndroidTool "$JavaHome/bin/javac.exe" (@('-encoding', 'UTF-8', '-source', '17', '-target', '17',
    '-classpath', $platform, '-d', "$build/classes") + $sources)
Invoke-AndroidTool "$JavaHome/bin/jar.exe" @('--create', '--file', "$build/classes.jar", '-C', "$build/classes", '.')
Invoke-AndroidTool "$JavaHome/bin/java.exe" @('-cp', "$tools/lib/d8.jar", 'com.android.tools.r8.D8', '--release',
    '--min-api', '26', '--lib', $platform, '--output', "$build/dex", "$build/classes.jar")
Copy-Item -LiteralPath "$build/resources.apk" -Destination "$build/unsigned.apk" -Force
Push-Location "$build/dex"
try { Invoke-AndroidTool "$tools/aapt.exe" @('add', '-f', "$build/unsigned.apk", 'classes.dex') }
finally { Pop-Location }
Invoke-AndroidTool "$tools/zipalign.exe" @('-f', '-p', '4', "$build/unsigned.apk", "$build/aligned.apk")
if (-not (Test-Path -LiteralPath $keystore)) {
    Invoke-AndroidTool "$JavaHome/bin/keytool.exe" @('-genkeypair', '-keystore', $keystore, '-storepass', 'android',
        '-keypass', 'android', '-alias', 'androiddebugkey', '-dname', 'CN=Android Test,O=Truck Management,C=VN',
        '-keyalg', 'RSA', '-keysize', '2048', '-validity', '10000', '-storetype', 'JKS')
}
Invoke-AndroidTool "$JavaHome/bin/java.exe" @('-jar', "$tools/lib/apksigner.jar", 'sign', '--ks', $keystore,
    '--ks-key-alias', 'androiddebugkey', '--ks-pass', 'pass:android', '--key-pass', 'pass:android',
    '--v4-signing-enabled', 'false', '--out', "$build/signed.apk", "$build/aligned.apk")
Invoke-AndroidTool "$JavaHome/bin/java.exe" @('-jar', "$tools/lib/apksigner.jar", 'verify', '--verbose', "$build/signed.apk")
Invoke-AndroidTool "$tools/zipalign.exe" @('-c', '4', "$build/signed.apk")
Copy-Item -LiteralPath "$build/signed.apk" -Destination $outputApk -Force
Get-FileHash -LiteralPath $outputApk -Algorithm SHA256
Write-Output "APK: $outputApk"
