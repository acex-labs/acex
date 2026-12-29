ABOUT ACE-X
===========

ACE-X is an infrastructure-as-code platform for network devices. It holds the
configuration each device is intended to have (desired), snapshots of what has
actually been collected from them (observed), and around them the inventory
(nodes, assets, sites, regions), the physical topology from LLDP, telemetry
metrics, the operational state drivers read, compliance and vulnerabilities.

Action tools, such as ping, get_interface_status and get_running_config, run
live on a device now and wait for its answer; everything else reads what ACE-X
has stored.
