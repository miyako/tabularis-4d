//%attributes = {"invisible":true}
// Headless test server: seed data, start the SQL server and the Tabularis
// bridge, then idle until killed. --user-param may carry a JSON object
// {"bridgeListen": "127.0.0.1:19813", "bridgeToken": "...", "readOnly": false}.
var $param : Text
var $options; $status : Object
var $ignored : Integer
$ignored:=Get database parameter(User param value; $param)
$options:={listen: "127.0.0.1:19813"; token: "fixture-token-0123456789"}
If ($param#"")
	var $given : Object
	$given:=JSON Parse($param; Is object)
	$options.listen:=($given.bridgeListen=Null) ? $options.listen : $given.bridgeListen
	$options.token:=($given.bridgeToken=Null) ? $options.token : $given.bridgeToken
	$options.readOnly:=Bool($given.readOnly)
End if
Fixture_seed
START SQL SERVER
LOG EVENT(Into system standard outputs; "fixture: sql server ok="+String(OK)+"\n")
$status:=cs.Tabularis4D.Bridge.new().start($options)
LOG EVENT(Into system standard outputs; "fixture: bridge "+JSON Stringify({status: $status.status; port: $status.port; error: $status.error; stderr: $status.stderr})+"\n")
While (True)
	DELAY PROCESS(Current process; 60)
End while
