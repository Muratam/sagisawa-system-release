# PowerShell 用の runtime_api。runtime/platform/windows/ の AF_UNIX 接続を使うため、処理は runtime/client.py に任せる。
$run = '-I', '-X', 'utf8', '-c', 'import sys; sys.path.insert(0, sys.argv[1]); from runtime.client import main; sys.exit(main(sys.argv[2:]))', "$PSScriptRoot/../../.."
if ($MyInvocation.ExpectingInput) { $input | & $env:SAGISAWA_SYSTEM_PYTHON @run @args }
else { & $env:SAGISAWA_SYSTEM_PYTHON @run @args }
exit $LASTEXITCODE
