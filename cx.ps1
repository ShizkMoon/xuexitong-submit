# cx.ps1：学习通作业 CLI wrapper（pwsh）。
$argsJson = ConvertTo-Json -Compress @($args)
ego-browser nodejs -e "globalThis.__cxArgs=$argsJson; await import('file:///C:/Repos/xuexitong-submit/cx.mjs')"
