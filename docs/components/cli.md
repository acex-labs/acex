# CLI

The `acex-cli` package provides a command-line interface for interacting with a running ACE-X backend. All commands talk to the REST API through `acex-client`, so the backend does not need to be installed locally. The one exception is `acex node config show local`, which compiles ConfigMaps on your machine and needs the `acex` package.

## Install

```bash
pip install acex-cli
```

## Context management

The CLI manages named server profiles (contexts) so you can switch between ACE-X deployments:

```bash
acex context add --name prod --url https://acex.example.com
acex context use prod
acex context list
acex context show
```

`context add` saves the address and makes it the active context. If the deployment's certificate comes from an authority of its own, set `SSL_CERT_FILE` to that authority's certificate; the keychain of the machine is not read. `acex context verify-ssl false` turns the check off for the active context instead. The contexts are kept in `~/.acex/.acex_cli_context.json`.

## Signing in

When the backend has sign-in turned on, the first command opens a browser to sign in, and the token is kept in `~/.acex/token.json`. For scripts, set `ACEX_CLIENT_ID` and `ACEX_CLIENT_SECRET` to sign in as a client instead; `ACEX_ISSUER_URL` overrides the issuer. When the backend has sign-in turned off, nothing is needed.

## Output

The `list` and `show` commands print a table. These options work on most of them:

```bash
acex node list --format json            # json or csv instead of a table
acex node list --columns id,hostname    # only these columns
acex node list --no-header              # a table without its header
acex node list --limit 20 --offset 20   # a page at a time
```

`acex node config show` prints a table or `--format json`.

When something goes wrong, such as a wrong address, no login, a missing resource or a timeout, the command prints one line on stderr and exits with 1.

## Commands

### `acex node`

The main operational command group for working with deployed node instances. A node is given as an id or a hostname.

```bash
# List nodes with optional filters
acex node list
acex node list --site stockholm --admin-status active
acex node list --hostname rtr

# Show details for one node
acex node show rtr-01

# Open an SSH session directly
acex node connect rtr-01
```

#### `acex node config`

```bash
# Show the vendor-agnostic desired config
acex node config show desired rtr-01

# Only one part of it
acex node config show desired rtr-01 --path system.ntp

# Render it to Cisco IOS CLI
acex node config show desired rtr-01 --render

# Show the last collected running config
acex node config show observed rtr-01

# Compile the ConfigMaps in a local directory for a node in the inventory
acex node config show local rtr-01 --dir ./config_maps
```

`show local` reads the node from the API, so it needs a backend to talk to, and it needs the `acex` package installed to compile the ConfigMaps.

#### `acex node config diff`

```bash
# Compute the diff between observed and desired
acex node config diff plan rtr-01

# Output formats: tree (default), compact, flat, summary, json, commands
acex node config diff plan rtr-01 --format commands

# Review and apply the patch
acex node config diff apply rtr-01

# Only a part of the config, and also remove what the node holds there beyond its desired config
acex node config diff apply rtr-01 --path system.ntp --prune
```

`diff apply` has ACEX render the patch from a live read of the node, shows it and asks for confirmation. A worker then
sends it with the node's stored login and reads the node again to verify. It therefore needs a running worker, and, where
permissions are enforced, `operations.inspect`, `operations.apply` and `operations.runs.read`.

Without `--prune`, what the node holds beyond its desired config is left in place. With it, and without `--path`, the
removals reach the whole config, also the lines that keep you in, so read the patch before you confirm it. `diff plan`
compares with the last collected config and lists removals too.

### `acex site`

Which sites there are, and how each one is doing.

```bash
acex site list
acex site list --region emea --city Stockholm
acex site show stockholm-hq
acex site overview
acex site overview --region emea
```

`site show` prints the site with its contacts and the nodes at it (`--format json` or `csv` gives the site alone). `site overview` lists every site, also one without nodes, with its nodes, how many have no configuration collected, and the compliance of configuration and software as a percentage.

### `acex asset`

Physical hardware assets.

```bash
acex asset list
acex asset list --vendor cisco --assigned
acex asset show <id>
```

### `acex logical-node`

Logical nodes: the planned role, site and configuration of a node.

```bash
acex logical-node list
acex logical-node list --site stockholm --role core
acex logical-node show <id>
```

The ConfigMaps of a logical node are compiled by the backend whenever its desired configuration is asked for, for example with `acex node config show desired`. There is no separate compile command.

### `acex ned`

List installed NED drivers and their capabilities.

```bash
acex ned list
acex ned show cisco-ios-cli
```

### `acex oper`

The operational state the drivers last collected from the nodes.

```bash
acex oper kinds
acex oper show lldp_neighbors --site stockholm-hq
acex oper show facts --node-id 1 --node-id 2
```

### `acex metrics`

Time series from telemetry.

```bash
acex metrics list
acex metrics query reachability.latency site=stockholm-hq -r 1h --by node_id --stats
```

### `acex version`

```bash
acex version
```
