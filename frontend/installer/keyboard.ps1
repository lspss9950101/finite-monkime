# Adds the finite-monkime input method to (or with -Remove, removes it from) the current user's Chinese (Taiwan) keyboard list. The installer runs as the normal user.
param([switch]$Remove)

# 0404 = Chinese (Taiwan); {PIME TSF CLSID}{guid from ime.json}
$tip = '0404:{35F67E9D-A54D-4177-9697-8B0AB71A9E04}{C5BF4842-1E3A-4C84-8C91-B020147AF18F}'
$list = Get-WinUserLanguageList
$zh = $list | Where-Object { $_.LanguageTag -in 'zh-Hant-TW', 'zh-TW' } | Select-Object -First 1

if ($Remove) {
    if ($zh -and $zh.InputMethodTips.Contains($tip)) {
        [void]$zh.InputMethodTips.Remove($tip)
        Set-WinUserLanguageList $list -Force
    }
    exit 0
}

if (-not $zh) {
    $list.Add('zh-Hant-TW')
    $zh = $list | Where-Object { $_.LanguageTag -eq 'zh-Hant-TW' } | Select-Object -First 1
}
if (-not $zh.InputMethodTips.Contains($tip)) {
    $zh.InputMethodTips.Add($tip)
    Set-WinUserLanguageList $list -Force
}
