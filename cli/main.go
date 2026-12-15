// tabularis-4d connects Tabularis (https://tabularis.dev) to 4D.
//
// One executable, three roles:
//
//	tabularis-4d                     Tabularis driver: JSON-RPC 2.0 on stdin/stdout
//	tabularis-4d bridge --listen …   started by the 4D component; loopback HTTP
//	                                 relay to ORDA handlers running inside 4D
//	tabularis-4d --version           protocol and version as JSON
//	tabularis-4d describe            versions and supported modes
//	tabularis-4d inspect --text T    echo one argument (process-argument tests)
package main

import (
	"encoding/json"
	"fmt"
	"os"
)

const version = "0.1.10"

func main() {
	args := os.Args[1:]
	switch {
	case len(args) == 1 && args[0] == "--version":
		fmt.Printf(`{"protocol":1,"version":%q}`+"\n", version)
	case len(args) == 1 && args[0] == "describe":
		fmt.Printf(`{"protocol":1,"version":%q,"bridgeProtocol":%d,"modes":["plugin","bridge"]}`+"\n", version, bridgeProtocol)
	case len(args) == 3 && args[0] == "inspect" && args[1] == "--text":
		// Echoes one argument; used by the host tests to prove argument quoting.
		b, _ := json.Marshal(map[string]any{"protocol": 1, "text": args[2]})
		fmt.Println(string(b))
	case len(args) >= 1 && args[0] == "bridge":
		os.Exit(runBridge(args[1:]))
	case len(args) == 0:
		os.Exit(runPlugin(os.Stdin, os.Stdout))
	default:
		fmt.Fprintln(os.Stderr, `{"protocol":1,"error":{"code":"invalid_arguments","message":"usage: tabularis-4d [bridge --listen host:port | describe | inspect --text T | --version]"}}`)
		os.Exit(2)
	}
}
