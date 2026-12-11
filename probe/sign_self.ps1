# 生成自签名代码签名证书并给 onedir 包里的 exe 签名（内网/自用场景）
$ErrorActionPreference = 'Stop'
$outDir = 'D:\workspace\zhixue-downloader\sign'
New-Item -ItemType Directory -Path $outDir -Force | Out-Null

$subject = 'CN=Zhixue Downloader (self-signed),O=Personal,C=CN'
$cert = Get-ChildItem Cert:\CurrentUser\My |
    Where-Object { $_.Subject -eq $subject -and $_.HasPrivateKey } |
    Select-Object -First 1
if (-not $cert) {
    $cert = New-SelfSignedCertificate `
        -Subject $subject `
        -KeyAlgorithm RSA -KeyLength 3072 -HashAlgorithm SHA256 `
        -Type CodeSigningCert `
        -KeyUsage DigitalSignature `
        -TextExtension @('2.5.29.37={text}1.3.6.1.5.5.7.3.3') `
        -NotAfter (Get-Date).AddYears(5) `
        -CertStoreLocation 'Cert:\CurrentUser\My'
    Write-Host "已创建证书：$($cert.Thumbprint)"
} else {
    Write-Host "复用已有证书：$($cert.Thumbprint)"
}

$pfx = Join-Path $outDir 'zhixue-selfsigned.pfx'
$cer = Join-Path $outDir 'zhixue-selfsigned.cer'
$pwd = ConvertTo-SecureString -String 'zx-sign-2026' -Force -AsPlainText
Export-PfxCertificate -Cert $cert -FilePath $pfx -Password $pwd | Out-Null
Export-Certificate -Cert $cert -FilePath $cer | Out-Null
Write-Host "导出：$pfx ; $cer"

foreach ($store in @('Cert:\LocalMachine\Root', 'Cert:\LocalMachine\TrustedPublisher')) {
    try {
        Import-Certificate -FilePath $cer -CertStoreLocation $store | Out-Null
        Write-Host "已导入 $store"
    } catch {
        Write-Host "导入 $store 失败（需要管理员）：$($_.Exception.Message)"
    }
}
try {
    Import-Certificate -FilePath $cer -CertStoreLocation 'Cert:\CurrentUser\Root' | Out-Null
    Write-Host '已导入 Cert:\CurrentUser\Root'
} catch {
    Write-Host "导入 CurrentUser\Root 失败：$($_.Exception.Message)"
}

$signtool = 'C:\Program Files (x86)\Windows Kits\10\bin\10.0.26100.0\x64\signtool.exe'
$targets = @(
    'D:\workspace\zhixue-downloader\dist_onedir\zhixue-cli\zhixue-cli.exe',
    'D:\workspace\zhixue-downloader\dist_onedir\zhixue-gui\zhixue-gui.exe'
)
foreach ($exe in $targets) {
    if (-not (Test-Path $exe)) { Write-Host "跳过（不存在）：$exe"; continue }
    & $signtool sign /fd sha256 /td sha256 /tr http://timestamp.digicert.com /f $pfx /p 'zx-sign-2026' $exe | Out-Host
    $sig = Get-AuthenticodeSignature $exe
    Write-Host ("签名结果 {0}: {1}" -f (Split-Path $exe -Leaf), $sig.Status)
}
