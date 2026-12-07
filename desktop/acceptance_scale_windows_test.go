//go:build windows && acceptance

package main

import (
	"flag"
	"io"
	"strings"
	"testing"
)

func TestAcceptanceDeviceScaleIsExplicitAndRestricted(t *testing.T) {
	oldFlags, oldOutput, oldScale := flag.CommandLine, acceptanceOutput, acceptanceDeviceScale
	t.Cleanup(func() { flag.CommandLine, acceptanceOutput, acceptanceDeviceScale = oldFlags, oldOutput, oldScale })
	for _, value := range []string{"", "1", "1.25", "1.5", "0", "1.2", "2", "NaN", "1.5 --remote-debugging-port=9"} {
		t.Run(value, func(t *testing.T) {
			flag.CommandLine = flag.NewFlagSet("scale-test", flag.ContinueOnError)
			flag.CommandLine.SetOutput(io.Discard)
			acceptanceDeviceScale = ""
			acceptanceFlags()
			args := []string{}
			if value != "" {
				args = []string{"--ui-device-scale", value}
			}
			err := flag.CommandLine.Parse(args)
			valid := value == "" || value == "1" || value == "1.25" || value == "1.5"
			if (err == nil) != valid {
				t.Fatalf("parse %q: valid=%v error=%v", value, valid, err)
			}
			base := "--existing-arg=unchanged"
			actual := appendAcceptanceBrowserArgs(base)
			if valid && value != "" {
				if actual != base+" --force-device-scale-factor="+value {
					t.Fatalf("unexpected arguments: %s", actual)
				}
			} else if actual != base || strings.Contains(actual, "force-device") {
				t.Fatalf("invalid/default input changed arguments: %s", actual)
			}
		})
	}
}
