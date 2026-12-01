//%attributes = {"invisible":true}
// Runs in the worker "Tabularis4D.bridge", which owns the CLI process.
// SystemWorker callbacks (and so every ORDA request) execute in this worker.
#DECLARE($operation : Text; $options : Object; $state : Object)
var Tabularis4D_Agent : cs._BridgeAgent
Case of
	: ($operation="start")
		If (Tabularis4D_Agent#Null)
			If (Tabularis4D_Agent.alive())
				Use ($state)
					$state.status:="failed"
					$state.error:="A Tabularis bridge is already running in this worker"
				End use
				return
			End if
		End if
		Tabularis4D_Agent:=cs._BridgeAgent.new($options; $state)
		Tabularis4D_Agent.launch()
	: ($operation="stop")
		If (Tabularis4D_Agent#Null)
			Tabularis4D_Agent.stop()
		End if
End case
