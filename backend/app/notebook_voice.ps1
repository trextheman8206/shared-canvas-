param([Parameter(Mandatory=$true)][string]$Job)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$speaker = [System.Speech.Synthesis.SpeechSynthesizer]::new()
try {
    $voices = @($speaker.GetInstalledVoices() | Where-Object {$_.Enabled})
    if ($Job -eq 'list') {
        @($voices | ForEach-Object { @{name=$_.VoiceInfo.Name; gender=[string]$_.VoiceInfo.Gender} }) | ConvertTo-Json -Compress
        exit 0
    }
    $request = Get-Content -Raw -Encoding UTF8 -LiteralPath $Job | ConvertFrom-Json
    $directory = [System.IO.Path]::GetDirectoryName($Job)
    $format = [System.Speech.AudioFormat.SpeechAudioFormatInfo]::new(22050, 'Sixteen', 'Mono')
    for ($index = 0; $index -lt $request.lines.Count; $index++) {
        $turn = $request.lines[$index]
        $voice = $voices | Where-Object { [string]$_.VoiceInfo.Gender -eq $turn.gender } | Select-Object -First 1
        if (!$voice) { throw "An installed $($turn.gender) voice is required." }
        $speaker.SelectVoice($voice.VoiceInfo.Name)
        $path = Join-Path $directory ('voice-{0:000}.wav' -f $index)
        $speaker.SetOutputToWaveFile($path, $format)
        $speaker.Speak([string]$turn.text)
        $speaker.SetOutputToNull()
        [Console]::Out.WriteLine(('{{"done": {0}, "total": {1}}}' -f ($index + 1), $request.lines.Count))
        [Console]::Out.Flush()
    }
} finally {
    $speaker.Dispose()
}
