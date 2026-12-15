//%attributes = {"invisible":true}
var $ignored : Integer
var $parameter; $name; $target : Text
var $folderPath : Text
var $request; $result; $report : Object
var $tool : cs.Tabularis4D.Bridge
var $requestFile; $statusFile : 4D.File
var $renamedExecutable : 4D.File
var $invalid : Variant
var HOST_StatusFile : 4D.File
var HOST_Phase : Text
var HOST_PreviousHandler : Text
$ignored:=Get database parameter(User param value; $parameter)
If (Is Windows)
	$requestFile:=File($parameter; fk platform path)
Else
	$requestFile:=File($parameter; fk posix path)
End if
$request:=JSON Parse($requestFile.getText())
If (Is Windows)
	$statusFile:=File($request.status; fk platform path)
Else
	$statusFile:=File($request.status; fk posix path)
End if
$statusFile.setText("{\"success\":false,\"phase\":\"starting\"}")
HOST_StatusFile:=$statusFile
HOST_Phase:="constructor"
HOST_PreviousHandler:=Method called on error(ek local)
ON ERR CALL("Host_error"; ek local)
$target:="macOS-universal"
If (Is Windows)
	$target:="Windows-x64"
End if
$tool:=cs.Tabularis4D.Bridge.new($target)
$report:=New object("success"; True; "finished"; False; "cases"; New collection)
$report.compiled:=$tool._cli.compiled
HOST_Phase:="renamed executable"
If (Is Windows)
	$renamedExecutable:=File($request.executable; fk platform path)
Else
	$renamedExecutable:=File($request.executable; fk posix path)
End if
$report.renamedExecutable:=cs.Tabularis4D._Process.new().execute($renamedExecutable; New collection("--version"))
If (Not($report.renamedExecutable.ok))
	$report.success:=False
End if
If ($request.expectCompiled#$report.compiled)
	$report.success:=False
End if
HOST_Phase:="feature cases"
$result:=$tool.version()
$report.cases.push($result)
$report.version:=$result
If (Not($result.ok))
	$report.success:=False
Else
	If ($result.value.version#"0.1.10")
		$report.success:=False
	End if
End if
$result:=cs.Tabularis4D._CLI.new("tabularis-4d"; $target).execute(New collection("describe"))
If ($result.ok)
	$result.value:=JSON Parse($result.stdout)
End if
$report.cases.push($result)
If (Not($result.ok))
	$report.success:=False
End if
$report.describe:=$result
HOST_Phase:="bridge lifecycle"
var $bridge : Object
var $token : Text
var $http : 4D.HTTPRequest
$bridge:=New object
$token:="host-smoke-token-"+Replace string(Generate UUID; "-"; "")
$bridge.shortToken:=$tool.start(New object("listen"; "127.0.0.1:0"; "token"; "short"))
$bridge.start:=$tool.start(New object("listen"; "127.0.0.1:0"; "token"; $token; "readOnly"; True))
$bridge.start.token:=Null
$bridge.duplicate:=$tool.start(New object("listen"; "127.0.0.1:0"; "token"; $token))
$bridge.duplicate.token:=Null
If ($bridge.start.ok)
	$http:=4D.HTTPRequest.new($bridge.start.url+"/v1/rpc"; New object("method"; "POST"; "headers"; New object("Authorization"; "Bearer "+$token; "Content-Type"; "application/json"); "body"; "{\"method\":\"info\"}"; "dataType"; "text"; "timeout"; 20)).wait(25)
	$bridge.infoStatus:=$http.response.status
	$bridge.info:=JSON Parse($http.response.body)
	$http:=4D.HTTPRequest.new($bridge.start.url+"/v1/rpc"; New object("method"; "POST"; "headers"; New object("Authorization"; "Bearer "+$token); "body"; "{\"method\":\"insert\",\"params\":{\"table\":\"none\"}}"; "dataType"; "text"; "timeout"; 20)).wait(25)
	$bridge.readOnlyInsert:=JSON Parse($http.response.body)
	$http:=4D.HTTPRequest.new($bridge.start.url+"/v1/rpc"; New object("method"; "POST"; "body"; "{\"method\":\"info\"}"; "dataType"; "text"; "timeout"; 20)).wait(25)
	$bridge.unauthorizedStatus:=$http.response.status
End if
$bridge.stopped:=$tool.stop()
$bridge.restart:=$tool.start(New object("listen"; "127.0.0.1:0"; "token"; $token))
$bridge.restart.token:=Null
$bridge.restopped:=$tool.stop()
$report.bridge:=$bridge
If (($bridge.start.status#"running") | ($bridge.duplicate.ok) | ($bridge.shortToken.ok) | ($bridge.stopped.status#"stopped") | ($bridge.restart.status#"running") | ($bridge.restopped.status#"stopped"))
	$report.success:=False
End if
If ((Num($bridge.infoStatus)#200) | (Num($bridge.unauthorizedStatus)#401))
	$report.success:=False
End if
HOST_Phase:="missing executable"
$result:=cs.Tabularis4D._CLI.new("missing-cli"; $target).execute(New collection("--version"))
$report.missing:=$result
If ($result.error.code#"missing_executable")
	$report.success:=False
End if
$result:=cs.Tabularis4D.Bridge.new("unsupported-arm-target").version()
$report.unsupported:=$result
If ($result.error.code#"unsupported_architecture")
	$report.success:=False
End if
HOST_Phase:="launch failure"
$result:=cs.Tabularis4D._Process.new().execute($requestFile; New collection)
$report.launch:=$result
If ($result.error.code#"launch_failed")
	$report.success:=False
End if
HOST_Phase:="malformed protocol"
$result:=$tool._decode(New object("ok"; True; "stdout"; "not json"; "stderr"; ""; "exitCode"; 0); "version")
$report.protocol:=$result
If ($result.error.code#"invalid_protocol")
	$report.success:=False
End if
$report.protocolTypes:=New collection
For each ($name; New collection("{\"protocol\":true,\"version\":\"invalid\"}"; "{\"protocol\":false,\"version\":\"invalid\"}"))
	$result:=$tool._decode(New object("ok"; True; "stdout"; $name; "stderr"; ""; "exitCode"; 0); "version")
	$report.protocolTypes.push($result)
	If ($result.ok | ($result.error.code#"invalid_protocol"))
		$report.success:=False
	End if
End for each
$result:=$tool._decode(New object("ok"; True; "stdout"; "{\"protocol\":null,\"version\":\"invalid\"}"; "stderr"; ""; "exitCode"; 0); "version")
$report.protocolNull:=$result
If ($result.ok | ($result.error.code#"invalid_protocol"))
	$report.success:=False
End if
$report.protocolScalars:=New collection
For each ($name; New collection("true"; "false"; "null"; "1"; "[]"))
	$result:=$tool._decode(New object("ok"; True; "stdout"; $name; "stderr"; ""; "exitCode"; 0); "version")
	$report.protocolScalars.push($result)
	If ($result.ok | ($result.error.code#"invalid_protocol"))
		$report.success:=False
	End if
End for each
HOST_Phase:="File argument"
$result:=cs.Tabularis4D._CLI.new("tabularis-4d"; $target).execute(New collection("inspect"; "--text"; $requestFile))
$report.fileArgument:=$result
If (Not($result.ok))
	$report.success:=False
Else
	If (JSON Parse($result.stdout).text#$parameter)
		$report.success:=False
	End if
End if
$report.rejectedArguments:=New collection
HOST_Phase:="scalar arguments"
For each ($invalid; New collection(123; 1.25; True; False; Null; Current date; Current time; New collection; New object))
	$result:=cs.Tabularis4D._Process.new().execute($requestFile; New collection($invalid))
	$report.rejectedArguments.push(New object("type"; Value type($invalid); "result"; $result))
	If ($result.ok | ($result.error.code#"invalid_argument"))
		$report.success:=False
	End if
End for each
$report.rejectedNul:=New collection
HOST_Phase:="NUL arguments"
For each ($name; New collection(Char(0)+"prefix"; "middle"+Char(0)+"suffix"; "trailing"+Char(0)))
	$result:=cs.Tabularis4D._Process.new().execute($requestFile; New collection($name))
	$report.rejectedNul.push($result)
	If ($result.ok | ($result.error.code#"invalid_argument"))
		$report.success:=False
	End if
End for each
$report.missingFile:=cs.Tabularis4D._Process.new().execute(Null; New collection)
$report.missingArguments:=cs.Tabularis4D._Process.new().execute($requestFile; Null)
If ($report.missingFile.ok | ($report.missingFile.error.code#"invalid_argument"))
	$report.success:=False
End if
If ($report.missingArguments.ok | ($report.missingArguments.error.code#"invalid_argument"))
	$report.success:=False
End if
HOST_Phase:="Folder argument"
$result:=cs.Tabularis4D._CLI.new("tabularis-4d"; $target).execute(New collection("inspect"; "--text"; $requestFile.parent))
$report.folderArgument:=$result
$folderPath:=$requestFile.parent.path
If (Is Windows)
	$folderPath:=$requestFile.parent.platformPath
End if
If (Not($result.ok))
	$report.success:=False
Else
	If (JSON Parse($result.stdout).text#$folderPath)
		$report.success:=False
	End if
End if
$report.finished:=True
ON ERR CALL(HOST_PreviousHandler; ek local)
$statusFile.setText(JSON Stringify($report))
HOST_StatusFile:=Null
HOST_Phase:=""
HOST_PreviousHandler:=""
QUIT 4D
