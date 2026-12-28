# Makes a Windows Media film with the encoder that is part of Windows. ffmpeg's own one writes better time stamps than real films have.
#   powershell -File tests/wmv.ps1 -In FILE.mp4 -Folder FOLDER -Name FILM.wmv [-Rate 48000] [-Bits 192000] [-Kind WMA8 | WMA9]
param([string]$In, [string]$Folder, [string]$Name, [int]$Rate = 48000, [int]$Bits = 192000, [string]$Kind = 'WMA8')
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Storage.StorageFolder, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Media.Transcoding.MediaTranscoder, Windows.Media.Transcoding, ContentType = WindowsRuntime]
$null = [Windows.Media.MediaProperties.MediaEncodingProfile, Windows.Media.MediaProperties, ContentType = WindowsRuntime]

function AsTask($operation) { [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq $operation } | Select-Object -First 1 }
function Await($operation, $type) { $task = (AsTask 'IAsyncOperation`1').MakeGenericMethod($type).Invoke($null, @($operation)); $task.Wait(); $task.Result }

$from = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($In)) ([Windows.Storage.StorageFile])
$place = Await ([Windows.Storage.StorageFolder]::GetFolderFromPathAsync($Folder)) ([Windows.Storage.StorageFolder])
$to = Await ($place.CreateFileAsync($Name, [Windows.Storage.CreationCollisionOption]::ReplaceExisting)) ([Windows.Storage.StorageFile])
$kinds = [Windows.Media.MediaProperties.MediaEncodingProfile]::CreateWmv([Windows.Media.MediaProperties.VideoEncodingQuality]::Qvga)
$kinds.Audio.Subtype = $Kind
$kinds.Audio.SampleRate = $Rate
$kinds.Audio.Bitrate = $Bits
$encoder = New-Object Windows.Media.Transcoding.MediaTranscoder
$encoder.HardwareAccelerationEnabled = $false
$ready = Await ($encoder.PrepareFileTranscodeAsync($from, $to, $kinds)) ([Windows.Media.Transcoding.PrepareTranscodeResult])
if (-not $ready.CanTranscode) { "cannot: $($ready.FailureReason)"; exit 1 }
(AsTask 'IAsyncActionWithProgress`1').MakeGenericMethod([double]).Invoke($null, @($ready.TranscodeAsync())).Wait()
