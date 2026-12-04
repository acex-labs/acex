# Changelog fragments for the Cisco Business CLI driver

One file per change, written for the network engineers who use ACEX: what
they now see on the device or in the differences ACEX reports. Add one with
your pull request; CI fails a pull request that changes this driver without
one. The files are compiled into
`src/acex_driver_cisco_business_cli/changelog.json` when a release is cut, which stamps the version
and date, so never edit that file. The notes appear under Settings > What's new.

```
python scripts/changelog.py new drivers/cisco_business_cli --kind fixed --title "A VLAN name is read from its interface section"
```

Same format and rules as the backend's: see `backend/changelog.d/README.md` and
`docs/guides/changelog.md`. `internal` satisfies the check for work users
cannot notice (refactoring, tests, a dependency bump).
