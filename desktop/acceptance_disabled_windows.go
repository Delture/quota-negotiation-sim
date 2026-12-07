//go:build windows && !acceptance

package main

import "github.com/egoist/mygo"

// Production builds contain no inspection HTTP server or page evaluation route.
func acceptanceFlags()                                {}
func installAcceptance(win *mygo.Window, root string) {}
func appendAcceptanceBrowserArgs(args string) string  { return args }
