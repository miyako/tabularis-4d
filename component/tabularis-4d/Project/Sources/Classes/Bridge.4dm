// Public facade: runs the loopback HTTP bridge that lets the Tabularis 4D
// driver read the catalog and edit rows through ORDA.
//
//   var $bridge : cs.Tabularis4D.Bridge
//   $bridge:=cs.Tabularis4D.Bridge.new()
//   $status:=$bridge.start({listen: "127.0.0.1:19813"; token: $secret})
//   ...
//   $bridge.stop()
//
// One bridge runs per 4D instance. It lives in the worker "Tabularis4D.bridge".

property _cli : cs._CLI

Class constructor($target : Text)
	This._cli:=cs._CLI.new("tabularis-4d"; $target)

// CLI version: {ok; value: {protocol; version}} or {ok: False; error}.
Function version()->$result : Object
	$result:=This._decode(This._cli.execute(["--version"]); "version")

// Validates a protocol-1 CLI JSON reply carrying a Text $field.
Function _decode($result : Object; $field : Text)->$decoded : Object
	var $payload : Variant
	If (Not($result.ok))
		return $result
	End if
	Try
		$payload:=JSON Parse($result.stdout)
	Catch
		$payload:=Null
	End try
	If (Value type($payload)#Is object)
		$result.ok:=False
		$result.error:={code: "invalid_protocol"; message: "CLI response must be a JSON object"}
		return $result
	End if
	If (((Value type($payload.protocol)#Is real) & (Value type($payload.protocol)#Is longint)) || ($payload.protocol#1) || (Value type($payload[$field])#Is text))
		$result.ok:=False
		$result.error:={code: "invalid_protocol"; message: "Unsupported CLI protocol version"}
		return $result
	End if
	$result.value:=$payload
	$decoded:=$result

// Starts the bridge and waits until it listens (or fails, or timeout elapses).
// $options: listen (Text, default "127.0.0.1:19813"), token (Text, >= 16 chars;
// generated when omitted), readOnly (Boolean), allowRemote (Boolean),
// timeout (seconds to wait, default 10).
// Returns {ok; status; port; url; token; error}.
Function start($options : Object)->$result : Object
	var $o; $state : Object
	var $resolved : Object
	var $deadline : Integer
	$o:=($options=Null) ? {} : OB Copy($options)
	If (Value type($o.listen)#Is text)
		$o.listen:="127.0.0.1:19813"
	End if
	If (Value type($o.token)#Is text)
		$o.token:=Replace string(Generate UUID+Generate UUID; "-"; "")
	End if
	If (Length($o.token)<16)
		return {ok: False; status: "failed"; error: "token must be at least 16 characters"}
	End if
	$resolved:=This._cli.resolve()
	If (Not($resolved.ok))
		return {ok: False; status: "failed"; error: $resolved.error.message}
	End if
	$o.executable:=$resolved.file.platformPath
	$state:=This._state()
	var $busy : Text
	Use ($state)
		If (($state.status="starting") | ($state.status="running") | ($state.status="stopping"))
			$busy:=$state.status
		Else
			$state.status:="starting"
			$state.port:=0
			$state.error:=""
			$state.stderr:=""
			$state.epoch:=Generate UUID
		End if
	End use
	If ($busy#"")
		return {ok: False; status: $busy; error: "A Tabularis bridge is already active in this instance"}
	End if
	CALL WORKER("Tabularis4D.bridge"; "_BridgeWorker"; "start"; $o; $state)
	$deadline:=Milliseconds+(1000*(Num($o.timeout)=0 ? 10 : Num($o.timeout)))
	While (($state.status="starting") & (Milliseconds<$deadline))
		DELAY PROCESS(Current process; 3)
	End while
	$result:=This.status
	$result.token:=$o.token
	If ($result.status="starting")
		$result.error:="The bridge did not report readiness in time"
	End if

// Stops the bridge (closes its stdin; the CLI exits) and waits up to 5 s.
Function stop()->$result : Object
	var $state : Object
	var $deadline : Integer
	$state:=This._state()
	CALL WORKER("Tabularis4D.bridge"; "_BridgeWorker"; "stop")
	$deadline:=Milliseconds+5000
	While ((($state.status="running") | ($state.status="starting") | ($state.status="stopping")) & (Milliseconds<$deadline))
		DELAY PROCESS(Current process; 3)
	End while
	$result:=This.status

// {ok; status: "stopped"|"starting"|"running"|"stopping"|"failed"; port; url; error; stderr}
Function get status()->$result : Object
	var $state : Object
	$state:=This._state()
	$result:={ok: $state.status="running"; status: $state.status; port: $state.port; error: $state.error; stderr: $state.stderr}
	If ($state.port>0)
		$result.url:="http://127.0.0.1:"+String($state.port)
	End if

Function _state()->$state : Object
	If (Storage.Tabularis4D_bridge=Null)
		Use (Storage)
			If (Storage.Tabularis4D_bridge=Null)
				Storage.Tabularis4D_bridge:=New shared object("status"; "stopped"; "port"; 0; "error"; ""; "stderr"; ""; "epoch"; "")
			End if
		End use
	End if
	$state:=Storage.Tabularis4D_bridge
