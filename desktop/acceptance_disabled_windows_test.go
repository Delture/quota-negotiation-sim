//go:build windows && !acceptance

package main

import (
	"flag"
	"testing"
)

func TestProductionHasNoAcceptanceScaleFlagOrArgument(t *testing.T) {
	old := flag.CommandLine
	t.Cleanup(func() { flag.CommandLine = old })
	flag.CommandLine = flag.NewFlagSet("production-test", flag.ContinueOnError)
	acceptanceFlags()
	if flag.CommandLine.Lookup("ui-device-scale") != nil || flag.CommandLine.Lookup("ui-test-output") != nil {
		t.Fatal("acceptance flags exposed in production")
	}
	base := "--existing-arg=unchanged"
	if appendAcceptanceBrowserArgs(base) != base {
		t.Fatal("production helper changed browser arguments")
	}
}
