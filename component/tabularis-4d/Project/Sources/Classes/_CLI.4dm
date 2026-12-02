property executableName : Text
property target : Text

Class constructor($executableName : Text; $target : Text)
	This.executableName:=$executableName
	This.target:=$target
	If (This.target="")
		This.target:=Is Windows ? "Windows-x64" : "macOS-universal"
	End if

Function get compiled()->$compiled : Boolean
	$compiled:=Is compiled mode

// Locates the bundled executable for this platform: {ok; file} or {ok: False; error}.
Function resolve()->$result : Object
	var $platform; $name : Text
	var $file : 4D.File
	If (Not(Match regex("^[a-z][a-z0-9-]{0,62}$"; This.executableName)))
		return {ok: False; error: {code: "invalid_argument"; message: "Executable name must be a CLI basename, not a path"}}
	End if
	$name:=This.executableName
	Case of
		: (Is macOS)
			If (This.target#"macOS-universal")
				return {ok: False; error: {code: "unsupported_architecture"; message: "macOS requires macOS-universal"}}
			End if
			$platform:="macOS"
		: (Is Windows)
			If (This.target#"Windows-x64")
				return {ok: False; error: {code: "unsupported_architecture"; message: "Explicit Windows-x64 selection is required; native Windows ARM64 is not supported"}}
			End if
			$platform:="Windows"
			$name+=".exe"
		Else
			return {ok: False; error: {code: "unsupported_platform"; message: "Only macOS and Windows are supported"}}
	End case
	$file:=Folder("/RESOURCES").folder("bin").folder($platform).file($name)
	If (Not($file.exists))
		return {ok: False; error: {code: "missing_executable"; message: $file.path}}
	End if
	return {ok: True; file: File($file.platformPath; fk platform path)}

Function execute($arguments : Collection)->$result : Object
	var $resolved : Object
	If ($arguments=Null)
		return {ok: False; error: {code: "invalid_argument"; message: "Arguments collection is required"}}
	End if
	$resolved:=This.resolve()
	If (Not($resolved.ok))
		return $resolved
	End if
	$result:=cs._Process.new().execute($resolved.file; $arguments)
