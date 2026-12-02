# BlueLink HTTP fallback (localhost only).
# Used only when neither Python nor Node.js is available.
# NOTE: Web Bluetooth requires HTTPS on phones; this mode is for local preview only.
param([int]$Port = 8443)

$ErrorActionPreference = 'Stop'
$root = Join-Path $PSScriptRoot 'dist'
$index = Join-Path $root 'index.html'

if (-not (Test-Path -LiteralPath $index)) {
    Write-Host "[ERROR] dist/index.html not found."
    exit 1
}

$listener = New-Object System.Net.HttpListener
$listener.Prefixes.Add("http://localhost:$Port/")
try {
    $listener.Start()
} catch {
    Write-Host "[ERROR] Cannot listen on port $Port : $($_.Exception.Message)"
    Write-Host "Try another port:  start.bat 9443"
    exit 1
}

$rootFull = [System.IO.Path]::GetFullPath($root)
$mime = @{
    '.html'       = 'text/html; charset=utf-8'
    '.js'         = 'text/javascript; charset=utf-8'
    '.css'        = 'text/css; charset=utf-8'
    '.json'       = 'application/json; charset=utf-8'
    '.webmanifest'= 'application/manifest+json; charset=utf-8'
    '.png'        = 'image/png'
    '.jpg'        = 'image/jpeg'
    '.svg'        = 'image/svg+xml'
    '.ico'        = 'image/x-icon'
}

Write-Host ("=" * 56)
Write-Host "BlueLink web server (HTTP fallback mode, localhost only)"
Write-Host "  Open:  http://localhost:$Port/"
Write-Host ""
Write-Host "[WARN] Web Bluetooth on phones REQUIRES HTTPS."
Write-Host "[WARN] In this mode only the local browser can preview the UI."
Write-Host "[WARN] Install Python 3 or Node.js to enable phone access."
Write-Host "Press Ctrl+C to stop."
Write-Host ("=" * 56)

while ($listener.IsListening) {
    try {
        $ctx = $listener.GetContext()
    } catch {
        break
    }
    $req = $ctx.Request
    $res = $ctx.Response
    try {
        $p = [System.Uri]::UnescapeDataString($req.Url.AbsolutePath)
        if ($p -eq '/' -or [string]::IsNullOrEmpty($p)) { $p = '/index.html' }
        $rel = $p.TrimStart('/').Replace('/', [System.IO.Path]::DirectorySeparatorChar)
        $file = [System.IO.Path]::GetFullPath((Join-Path $root $rel))

        if (-not $file.StartsWith($rootFull)) {
            $res.StatusCode = 403
        } elseif (Test-Path -LiteralPath $file -PathType Leaf) {
            $bytes = [System.IO.File]::ReadAllBytes($file)
            $ext = [System.IO.Path]::GetExtension($file).ToLowerInvariant()
            if ($mime.ContainsKey($ext)) {
                $res.ContentType = $mime[$ext]
            } else {
                $res.ContentType = 'application/octet-stream'
            }
            $res.ContentLength64 = $bytes.Length
            $res.OutputStream.Write($bytes, 0, $bytes.Length)
        } else {
            $res.StatusCode = 404
        }
    } catch {
        $res.StatusCode = 500
    } finally {
        $res.Close()
    }
}
