//%attributes = {"invisible":true}
// Seeds deterministic sample rows when the data file is empty.
var $c : cs.CustomersEntity
var $o : cs.OrdersEntity
var $i : Integer
If (ds.Customers.all().length=0)
	For ($i; 1; 25)
		$c:=ds.Customers.new()
		$c.name:="Customer "+String($i; "00")
		$c.email:="c"+String($i)+"@example.com"
		$c.created:=Add to date(!2024-01-01!; 0; 0; $i)
		$c.active:=($i%2)=0
		$c.notes:=($i=1) ? "Ünïcödé — 日本語 'quoted'" : ""
		$c.extra:={rank: $i}
		$c.save()
		$o:=ds.Orders.new()
		$o.customerID:=$c.ID
		$o.amount:=$i*1.25
		$o.qty:=$i
		$o.serial:=1000000000+$i
		$o.placedAt:=?08:30:00?+$i
		$o.save()
	End for
End if
