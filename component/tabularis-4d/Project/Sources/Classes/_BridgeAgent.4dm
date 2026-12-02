// Owns the bridge CLI process. Instances live in the worker
// "Tabularis4D.bridge"; This is also the 4D.SystemWorker options object, so
// the callbacks below run in that worker.

property dataType : Text
property encoding : Text
property hideWindow : Boolean
property currentDirectory : 4D.Folder
property worker : 4D.SystemWorker
property state : Object
property options : Object
property buffer : Text
property catalog : cs._Catalog
property stopping : Boolean

Class constructor($options : Object; $state : Object)
	This.dataType:="text"
	This.encoding:="UTF-8"
	This.hideWindow:=True
	This.options:=$options
	This.state:=$state
	This.buffer:=""
	This.stopping:=False
	This.catalog:=cs._Catalog.new(Bool($options.readOnly))

Function launch()
	var $file : 4D.File
	var $command : Text
	$file:=File(This.options.executable; fk platform path)
	This.currentDirectory:=$file.parent
	$command:=cs._Process.new().quote($file.path)+" bridge --listen "+cs._Process.new().quote(This.options.listen)
	If (Bool(This.options.allowRemote))
		$command+=" --allow-remote"
	End if
	Try
		This.worker:=4D.SystemWorker.new($command; This)
	Catch
		This._finish("failed"; "4D could not start the bridge: "+Last errors[0].message)
		return
	End try
	If (This.worker=Null)
		This._finish("failed"; "4D could not start the bridge")
		return
	End if
	This._send({kind: "hello"; protocol: 1; token: This.options.token})

Function alive()->$alive : Boolean
	$alive:=(This.worker#Null) && Not(This.worker.terminated)

Function stop()
	If (Not(This.alive()))
		return
	End if
	This.stopping:=True
	Use (This.state)
		This.state.status:="stopping"
	End use
	This.worker.closeInput()
	This.worker.wait(3)
	If (Not(This.worker.terminated))
		This.worker.terminate()
	End if

Function _send($message : Object)
	If (This.alive())
		This.worker.postMessage(JSON Stringify($message)+Char(Line feed))
	End if

Function _finish($status : Text; $error : Text)
	Use (This.state)
		This.state.status:=$status
		This.state.port:=0
		If ($error#"")
			This.state.error:=$error
		End if
	End use

Function onData($worker : 4D.SystemWorker; $event : Object)
	var $line : Text
	var $at : Integer
	This.buffer+=String($event.data)
	$at:=Position(Char(Line feed); This.buffer; *)
	While ($at>0)
		$line:=Substring(This.buffer; 1; $at-1)
		This.buffer:=Substring(This.buffer; $at+1)
		If ($line#"")
			This._handle($line)
		End if
		$at:=Position(Char(Line feed); This.buffer; *)
	End while

Function _handle($line : Text)
	var $message; $reply : Object
	Try
		$message:=JSON Parse($line; Is object)
	Catch
		return
	End try
	Case of
		: ($message.kind="ready")
			Use (This.state)
				This.state.status:="running"
				This.state.port:=Num($message.port)
			End use
		: ($message.kind="failed")
			This._finish("failed"; String($message.message))
		: ($message.kind="request")
			$reply:=This.catalog.dispatch(String($message.method); ($message.params=Null) ? {} : $message.params)
			$reply.kind:="response"
			$reply.id:=$message.id
			This._send($reply)
	End case

Function onDataError($worker : 4D.SystemWorker; $event : Object)
	Use (This.state)
		This.state.stderr:=Substring(This.state.stderr+String($event.data); 1; 4000)
	End use

Function onError($worker : 4D.SystemWorker; $event : Object)
	This._finish("failed"; "The bridge process reported an error")

Function onTerminate($worker : 4D.SystemWorker; $event : Object)
	If (This.stopping)
		This._finish("stopped"; "")
	Else
		If (This.state.status#"failed")
			This._finish("failed"; "The bridge exited unexpectedly (exit code "+String($worker.exitCode)+")")
		End if
	End if
