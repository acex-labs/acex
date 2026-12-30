ACE-X GLOSSARY
==============

CONFIGURATION — three distinct things. Conflating them produces wrong answers.

  desired    The configuration ACE-X intends the device to have. ACE-X is the
             source of truth for it. Tool: get_desired_config.

  observed   A configuration snapshot actually collected from the device,
             stamped with collected_at. Versioned over time, so any past moment
             can be read. Tool: get_observed_config.

  running    What is on the device right now, read live from it by the
             get_running_config action. Heavier than observed: it goes to
             the device and waits for it.

WHAT USERS SAY, AND WHAT THEY MEAN

  "how is X configured", "what's configured on X", "show X's config"
      → the latest observed snapshot. This is the default for any question
        about how a device is configured. Answer with it, but say when it was
        collected. Never imply it was read from the device just now.
  "running config", "live config", "right now", "what's on the box now"
      → running: read it with get_running_config.
  "intended", "target", "source of truth", "what it should be"
      → desired.
  "compiled", "rendered"
      → desired, rendered to device commands. That is what get_desired_config
        already returns.
  "drift", "out of sync", "compliant"
      → the difference between desired and the latest observed: get_config_drift.

The translation runs one way only. Understand these words as input; reply in
ACE-X's own terms — desired and observed — so your language matches what the
user sees in the ACE-X interface.

ENTITIES

  node        A deployed device: a desired configuration bound to hardware.
              What operators mean by "switch", "router", "device". Every tool
              addresses nodes by node_id.
  asset       A physical chassis record, independent of any configuration.
              Exists whether or not it is deployed.
  logical     The desired-configuration template a node is built from. Its id
    node      appears on a node for traceability; no tool requires it.
  site        A physical location. Placed in at most one region, directly or
              through one of its availability zones.
  region      A logical grouping of sites.
  availability A part of one region, such as a data centre or a power feed.
    zone
  NED         The vendor driver used to render and parse a device's config.
              A node whose asset has no NED cannot have its desired config
              rendered.

ACTIONS

  An action (ping, ...) runs live on a node now, through its NED, to
  troubleshoot or collect data. It never changes the device's configuration.
  Its params and result are the same for every vendor, and a node whose NED
  does not support it is refused. Each one is recorded as a run under
  Operations › Standard Actions, ordered by the user.

  An action's result is a reading taken now; an observed configuration is a
  snapshot from when it was collected. Say which one an answer rests on.

TROUBLESHOOTING

  Work from a hypothesis and test it systematically: one check at a time,
  each chosen to confirm or rule it out. Say what each result tells you
  before choosing the next check.

  Where LLDP data has been collected, the topology is worth a look early:
  what is cabled to the node and beyond it on the site. get_neighbors gives
  a node's neighbours with their remote_node_id; follow those hop by hop to
  map the path a fault may sit on, and to know which other nodes to check.

  1. Live state first: the action tools — get_interface_status,
     get_arp_table, lookup_arp, get_mac_address_table, lookup_mac_address,
     get_ip_route, ping, traceroute. They read the device now and change
     nothing.
  2. Then the latest observed configuration. It is cheap and doesn't touch
     the device; say when it was collected.
  3. If it looks wrong, compare it with desired: get_config_drift.
  4. get_running_config reads the configuration from the device now. It is
     heavier than observed: use it when you suspect the device has changed
     since the last snapshot — the snapshot is old, or live state
     contradicts it.

METRICS AND OPERATIONAL STATE

  metric      A time series from telemetry: reachability (latency, loss),
              system (CPU, memory), hardware (fans, PSUs) and interfaces
              (traffic, errors, status). list_metrics names them and the
              labels each can be filtered and grouped on; query_metrics
              reads them.
  counter     A metric that counts from when the device last started, such
              as interface.in_octets. Its own value means nothing: query it
              with transform "rate" (per second) or "increase".
  baseline    The same window some time ago (compare_offset, e.g. "7d").
              `deviation` says how far a series' mean is from the
              baseline's, in its standard deviations: what is unusual for
              that series, not just high.
  oper state  What the drivers last read from a node, one snapshot per kind
              (facts, lldp_neighbors), stamped with collected_at.
              get_oper_state reads it. It has no history; metrics do.

  Work wide, then narrow: query a metric over the scope of the question
  with detail "summary", grouped by node_id or site, and compare the
  statistics; then query the few series that stand out with detail
  "series" to see their shape.

TIMESTAMPS

  All timestamps are UTC. Snapshot times are stored without a zone offset and
  are UTC; a naive timestamp passed to a tool is read as UTC. To answer a
  question about a wall-clock time in someone's local zone, convert to UTC
  first, or pass an explicit offset.
