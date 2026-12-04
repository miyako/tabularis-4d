// ORDA handlers behind the bridge. Every method takes a params object and
// returns a value; dispatch() wraps it as {result} or {error: {code; message}}.
// Result shapes follow the Tabularis plugin RPC contract where one exists.

property readOnly : Boolean

Class constructor($readOnly : Boolean)
	This.readOnly:=$readOnly

Function dispatch($method : Text; $params : Object)->$reply : Object
	var $result : Variant
	Try
		Case of
			: ($method="info")
				$result:=This.info()
			: ($method="tables")
				$result:=This.tables()
			: ($method="columns")
				$result:=This.columns($params)
			: ($method="foreignKeys")
				$result:=This.foreignKeys($params)
			: ($method="indexes")
				$result:=This.indexes($params)
			: ($method="select")
				$result:=This.select($params)
			: ($method="filter")
				$result:=This.filter($params)
			: ($method="insert")
				$result:=This.insert($params)
			: ($method="update")
				$result:=This.update($params)
			: ($method="delete")
				$result:=This.delete($params)
			: ($method="blob")
				$result:=This.blob($params)
			Else
				return {error: {code: "method_not_found"; message: "Unknown bridge method: "+$method}}
		End case
		$reply:={result: $result}
	Catch
		$reply:={error: {code: "4d_error"; message: This._lastError()}}
	End try

Function _lastError()->$message : Text
	var $errors : Collection
	$errors:=Last errors
	If (($errors=Null) || ($errors.length=0))
		return "Unknown 4D error"
	End if
	$message:=String($errors[0].message)
	// 4D's own codes help diagnosis; the bridge's messages (T4DB) stand alone.
	If (($errors[0].errCode#Null) && (String($errors[0].componentSignature)#"T4DB"))
		$message+=" ("+String($errors[0].errCode)+")"
	End if

Function _fail($message : Text)
	throw({errCode: 1; componentSignature: "T4DB"; message: $message})

Function info()->$info : Object
	var $port : Integer
	Try
		$port:=Get database parameter(SQL Server Port ID)
	Catch
		$port:=0  // tool4d has no SQL server
	End try
	$info:={database: File(Structure file(*); fk platform path).name; application: Application type; version: Application version(*); readOnly: This.readOnly; sqlPort: $port; bridgeProtocol: 1}

Function tables()->$tables : Collection
	var $t : Integer
	$tables:=[]
	For ($t; 1; Last table number)
		If (Is table number valid($t))
			$tables.push({name: Table name($t); schema: Null; comment: Null})
		End if
	End for

Function _table($name : Text)->$t : Integer
	For ($t; 1; Last table number)
		If (Is table number valid($t))
			If (Table name($t)=$name)
				return $t
			End if
		End if
	End for
	This._fail("Unknown table: "+$name)

Function _dataClass($name : Text)->$dc : 4D.DataClass
	var $t : Integer
	$t:=This._table($name)
	$dc:=ds[Table name($t)]
	If ($dc=Null)
		This._fail("Table "+$name+" has no primary key, so ORDA cannot address it")
	End if

Function _typeName($fieldType : Integer)->$name : Text
	Case of
		: ($fieldType=Is alpha field)
			$name:="VARCHAR"
		: ($fieldType=Is text)
			$name:="TEXT"
		: ($fieldType=Is real)
			$name:="REAL"
		: ($fieldType=35)  // Float
			$name:="FLOAT"
		: ($fieldType=Is integer)
			$name:="SMALLINT"
		: ($fieldType=Is longint)
			$name:="INT"
		: ($fieldType=Is integer 64 bits)
			$name:="INT64"
		: ($fieldType=Is date)
			$name:="DATE"
		: ($fieldType=Is time)
			$name:="TIME"
		: ($fieldType=Is boolean)
			$name:="BOOLEAN"
		: ($fieldType=Is picture)
			$name:="PICTURE"
		: ($fieldType=Is BLOB)
			$name:="BLOB"
		: ($fieldType=Is object)
			$name:="JSON"
		Else
			$name:="TYPE_"+String($fieldType)
	End case

// Field descriptors in field-number order: {name; number; type; length; indexed; unique}
Function _fields($t : Integer)->$fields : Collection
	var $f; $type; $length : Integer
	var $indexed; $unique; $invisible : Boolean
	$fields:=[]
	For ($f; 1; Last field number($t))
		If (Is field number valid($t; $f))
			GET FIELD PROPERTIES($t; $f; $type; $length; $indexed; $unique; $invisible)
			$fields.push({name: Field name($t; $f); number: $f; type: $type; length: $length; indexed: $indexed; unique: $unique})
		End if
	End for

Function columns($params : Object)->$columns : Collection
	var $t : Integer
	var $field; $column; $attr : Object
	var $dc : 4D.DataClass
	var $pk : Text
	$t:=This._table(String($params.table))
	$dc:=ds[Table name($t)]
	If ($dc#Null)
		$pk:=$dc.getInfo().primaryKey
	End if
	$columns:=[]
	For each ($field; This._fields($t))
		$column:={name: $field.name; data_type: This._typeName($field.type); is_nullable: True; default_value: Null; is_pk: $field.name=$pk; is_auto_increment: False; character_maximum_length: Null; numeric_precision: Null; numeric_scale: Null; comment: Null}
		If (($field.type=Is alpha field) & ($field.length>0))
			$column.character_maximum_length:=$field.length
		End if
		If ($dc#Null)
			$attr:=$dc[$field.name]
			If ($attr#Null)
				$column.is_auto_increment:=Bool($attr.autoFilled)
				$column.is_nullable:=Not(Bool($attr.mandatory))
			End if
		End if
		$columns.push($column)
	End for each

Function foreignKeys($params : Object)->$keys : Collection
	var $t; $oneTable; $oneField; $choiceField : Integer
	var $autoOne; $autoMany : Boolean
	var $field : Object
	$t:=This._table(String($params.table))
	$keys:=[]
	For each ($field; This._fields($t))
		$oneTable:=0
		GET RELATION PROPERTIES($t; $field.number; $oneTable; $oneField; $choiceField; $autoOne; $autoMany)
		If ($oneTable>0)
			$keys.push({name: "fk_"+Table name($t)+"_"+$field.name; column_name: $field.name; ref_table: Table name($oneTable); ref_column: Field name($oneTable; $oneField); ref_schema: Null; on_update: Null; on_delete: Null; seq_in_fk: 1})
		End if
	End for each

// Single-field indexes only: 4D has no language command listing composite indexes.
Function indexes($params : Object)->$indexes : Collection
	var $t : Integer
	var $field : Object
	var $pk : Text
	var $dc : 4D.DataClass
	$t:=This._table(String($params.table))
	$dc:=ds[Table name($t)]
	If ($dc#Null)
		$pk:=$dc.getInfo().primaryKey
	End if
	$indexes:=[]
	For each ($field; This._fields($t))
		If ($field.indexed)
			$indexes.push({index_name: ($field.name=$pk) ? "PRIMARY" : (Table name($t)+"_"+$field.name); columns: [$field.name]; is_unique: $field.unique; is_primary: $field.name=$pk})
		End if
	End for each

// {table; order; desc; offset; limit} -> {columns; rows; total}
Function select($params : Object)->$result : Object
	var $dc : 4D.DataClass
	var $es : 4D.EntitySelection
	$dc:=This._dataClass(String($params.table))
	$es:=$dc.all()
	If (String($params.order)#"")
		If ($dc[$params.order]=Null)
			This._fail("Unknown column: "+$params.order)
		End if
		$es:=$es.orderBy($params.order+(Bool($params.desc) ? " desc" : " asc"))
	End if
	$result:=This._page($dc; $es; $params)

// {table; where; orderBy; offset; limit} -> {columns; rows; total}
// Runs SELECT * FROM table WHERE <where> [ORDER BY <orderBy>] with QUERY BY SQL
// (4D's SQL engine; the SQL server need not run). Not available in tool4d.
// QUERY BY SQL is not thread safe: this class runs in the cooperative worker
// "Tabularis4D.bridge", one request at a time.
Function filter($params : Object)->$result : Object
	var $dc : 4D.DataClass
	var $es : 4D.EntitySelection
	var $t : Integer
	var $where; $orderBy; $formula; $message : Text
	var $errors : Collection
	$dc:=This._dataClass(String($params.table))
	$t:=$dc.getInfo().tableNumber
	$where:=String($params.where)
	$orderBy:=String($params.orderBy)
	This._guardSQL("where"; $where)
	This._guardSQL("orderBy"; $orderBy)
	$formula:=($where="") ? "1 = 1" : $where
	If ($orderBy#"")
		$formula+=" ORDER BY "+$orderBy
	End if
	Try
		QUERY BY SQL(Table($t)->; $formula)
	Catch
		$errors:=Last errors
		If (($errors#Null) && ($errors.length>0) && (Num($errors[0].errCode)=33))
			This._fail("Filtering through the 4D bridge needs 4D or 4D Server (QUERY BY SQL is not available in tool4d); use the 4D SQL server or browse without a WHERE clause")
		End if
		$message:=This._lastError()
		This._fail("4D SQL: "+$message)
	End try
	// The entity selection is tied to the current selection until copied.
	$es:=Create entity selection(Table($t)->).copy()
	REDUCE SELECTION(Table($t)->; 0)
	$result:=This._page($dc; $es; $params)

// Refuses what a browse condition has no use for and could misuse: 4D
// expression references (:var, <<var>>), ODBC escapes ({fn ...}), statement
// separators and comments. Text inside 'strings' and [identifiers] is ignored.
Function _guardSQL($name : Text; $sql : Text)
	var $i; $length : Integer
	var $c; $quote : Text
	$length:=Length($sql)
	$i:=1
	While ($i<=$length)
		$c:=$sql[[$i]]
		Case of
			: ($quote="'")
				If ($c="'")
					If (($i<$length) && ($sql[[$i+1]]="'"))
						$i+=1
					Else
						$quote:=""
					End if
				End if
			: ($quote="[")
				If ($c="]")
					$quote:=""
				End if
			: (($c="'") || ($c="["))
				$quote:=$c
			: (Position($c; ":;{}"; *)>0)
				This._fail("Not allowed in a bridge "+$name+" clause: "+$c)
			: (($c="<") && ($i<$length) && ($sql[[$i+1]]="<"))
				This._fail("Not allowed in a bridge "+$name+" clause: <<")
			: (($c="-") && ($i<$length) && ($sql[[$i+1]]="-"))
				This._fail("Not allowed in a bridge "+$name+" clause: --")
			: (($c="/") && ($i<$length) && ($sql[[$i+1]]="*"))
				This._fail("Not allowed in a bridge "+$name+" clause: /*")
		End case
		$i+=1
	End while
	If ($quote#"")
		This._fail("Unterminated "+(($quote="'") ? "string" : "identifier")+" in the bridge "+$name+" clause")
	End if

Function _page($dc : 4D.DataClass; $es : 4D.EntitySelection; $params : Object)->$result : Object
	var $entity : 4D.Entity
	var $fields : Collection
	var $field : Object
	var $row : Collection
	var $offset; $limit : Integer
	$fields:=This._fields($dc.getInfo().tableNumber)
	$offset:=Num($params.offset)
	$limit:=Num($params.limit)
	$result:={columns: $fields.extract("name"); rows: []; total: $es.length}
	If ($limit<=0)
		return $result
	End if
	For each ($entity; $es.slice($offset; $offset+$limit))
		$row:=[]
		For each ($field; $fields)
			$row.push(This._out($entity[$field.name]; $field.type; True))
		End for each
		$result.rows.push($row)
	End for each

// 4D value -> JSON value as Tabularis renders it.
Function _out($value : Variant; $type : Integer; $inline : Boolean)->$json : Variant
	var $blob : Blob
	var $text : Text
	Case of
		: ($value=Null)
			$json:=Null
		: ($type=Is date)
			$json:=($value=!00-00-00!) ? Null : String($value; "yyyy-MM-dd")
		: ($type=Is time)
			$json:=Time string(Num($value))
		: ($type=Is picture)
			If (Picture size($value)=0)
				return Null
			End if
			PICTURE TO BLOB($value; $blob; ".png")
			$json:=This._wire($blob; "image/png"; $inline)
		: ($type=Is BLOB)
			$blob:=$value
			If (BLOB size($blob)=0)
				return Null
			End if
			$json:=This._wire($blob; "application/octet-stream"; $inline)
		Else
			$json:=$value
	End case

// Tabularis BLOB wire format. Inline grid values carry data up to 256 KB.
Function _wire($blob : Blob; $mime : Text; $inline : Boolean)->$wire : Text
	var $text : Text
	If ($inline && (BLOB size($blob)>262144))
		return "BLOB:"+String(BLOB size($blob))+":"+$mime+":"
	End if
	BASE64 ENCODE($blob; $text)
	$wire:="BLOB:"+String(BLOB size($blob))+":"+$mime+":"+$text

// JSON value from Tabularis -> 4D value for a field type.
Function _in($value : Variant; $type : Integer)->$out : Variant
	var $blob : Blob
	var $picture : Picture
	var $text : Text
	var $parts : Collection
	If ($value=Null)
		return Null
	End if
	Case of
		: ($type=Is date)
			$out:=Date(Substring(String($value); 1; 10))
		: ($type=Is time)
			$out:=Time(String($value))
		: ($type=Is boolean)
			$out:=(Value type($value)=Is boolean) ? $value : (["true"; "1"; "yes"; "y"; "t"].indexOf(Lowercase(String($value)))>=0)
		: (($type=Is real) | ($type=35) | ($type=Is integer) | ($type=Is longint) | ($type=Is integer 64 bits))
			$out:=(Value type($value)=Is text) ? Num($value; ".") : $value
		: ($type=Is object)
			$out:=(Value type($value)=Is text) ? JSON Parse($value) : $value
		: (($type=Is BLOB) | ($type=Is picture))
			$parts:=Split string(String($value); ":")
			If (($parts.length<4) || ($parts[0]#"BLOB"))
				This._fail("Binary values must use the BLOB:<size>:<mime>:<base64> format")
			End if
			$text:=$parts.slice(3).join(":")
			BASE64 DECODE($text; $blob)
			If ($type=Is picture)
				BLOB TO PICTURE($blob; $picture)
				$out:=$picture
			Else
				$out:=$blob
			End if
		Else
			$out:=String($value)
	End case

Function _writable()
	If (This.readOnly)
		This._fail("The 4D bridge was started read-only")
	End if

Function _entity($dc : 4D.DataClass; $column : Text; $value : Variant)->$entity : 4D.Entity
	If ($column=$dc.getInfo().primaryKey)
		$entity:=$dc.get($value)
	Else
		If ($dc[$column]=Null)
			This._fail("Unknown column: "+$column)
		End if
		$entity:=$dc.query($column+" = :1"; $value).first()
	End if

Function _save($entity : 4D.Entity)
	var $status : Object
	$status:=$entity.save(dk auto merge)
	If (Not($status.success))
		This._fail("Save failed: "+String($status.statusText))
	End if

Function _fieldType($dc : 4D.DataClass; $column : Text)->$type : Integer
	var $field : Object
	For each ($field; This._fields($dc.getInfo().tableNumber))
		If ($field.name=$column)
			return $field.type
		End if
	End for each
	This._fail("Unknown column: "+$column)

Function insert($params : Object)->$result : Object
	var $dc : 4D.DataClass
	var $entity : 4D.Entity
	var $key : Text
	This._writable()
	$dc:=This._dataClass(String($params.table))
	$entity:=$dc.new()
	If ($params.data#Null)
		For each ($key; $params.data)
			$entity[$key]:=This._in($params.data[$key]; This._fieldType($dc; $key))
		End for each
	End if
	This._save($entity)
	$result:={affected: 1; primaryKey: $entity.getKey()}

Function update($params : Object)->$result : Object
	var $dc : 4D.DataClass
	var $entity : 4D.Entity
	This._writable()
	$dc:=This._dataClass(String($params.table))
	$entity:=This._entity($dc; String($params.pkColumn); $params.pkValue)
	If ($entity=Null)
		return {affected: 0}
	End if
	$entity[$params.column]:=This._in($params.value; This._fieldType($dc; String($params.column)))
	This._save($entity)
	$result:={affected: 1}

Function delete($params : Object)->$result : Object
	var $dc : 4D.DataClass
	var $entity : 4D.Entity
	var $status : Object
	This._writable()
	$dc:=This._dataClass(String($params.table))
	$entity:=This._entity($dc; String($params.pkColumn); $params.pkValue)
	If ($entity=Null)
		return {affected: 0}
	End if
	$status:=$entity.drop()
	If (Not($status.success))
		This._fail("Delete failed: "+String($status.statusText))
	End if
	$result:={affected: 1}

// {table; column; pk: {name: value}} -> {mime; base64}
Function blob($params : Object)->$result : Object
	var $dc : 4D.DataClass
	var $entity : 4D.Entity
	var $key; $wire : Text
	var $type : Integer
	$dc:=This._dataClass(String($params.table))
	For each ($key; $params.pk)
		$entity:=This._entity($dc; $key; $params.pk[$key])
		break
	End for each
	If ($entity=Null)
		This._fail("Row not found")
	End if
	$type:=This._fieldType($dc; String($params.column))
	$wire:=String(This._out($entity[$params.column]; $type; False))
	If ($wire="")
		This._fail("No value")
	End if
	var $parts : Collection
	$parts:=Split string($wire; ":")
	$result:={mime: $parts[2]; base64: $parts.slice(3).join(":")}
