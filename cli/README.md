# ACE-X CLI

Command-line client for a running ACE-X backend. Every command calls the REST API through `acex-client`; the backend does not need to be installed where the CLI runs (only `acex node config show local` needs the `acex` package, see below).

## Installation

```bash
pip install acex-cli
```

This installs `acex-client` and `acex-devkit` as dependencies, not the backend.

## Development

```bash
cd cli
poetry install
```

## Usage

```bash
acex --help
acex context add --name local --url http://localhost:8080
acex node list
acex node show <hostname>
acex site overview
```

`acex context add` saves the address of a backend under a name and makes it the active context. `acex context list` shows the saved ones and `acex context use <name>` switches. They are kept in `~/.acex/.acex_cli_context.json`.

## Signing in

When the backend has sign-in turned on, the first command opens a browser to sign in, and the token is kept in `~/.acex/token.json`. For scripts, set `ACEX_CLIENT_ID` and `ACEX_CLIENT_SECRET` to sign in as a client instead (`ACEX_ISSUER_URL` overrides the issuer). When the backend has sign-in turned off, nothing is needed.

## Commands

- `acex context add | list | show | use | verify-ssl` - Which backend the commands talk to
- `acex node list | show | connect` - Nodes, and an SSH session to one
- `acex node config show desired | observed | local <node>` - A node's desired, observed or locally compiled configuration
- `acex node config diff plan | apply <node>` - What differs between observed and desired, and sending the patch. `apply` has ACEX render the patch from a live read and a worker send it; `--path system.ntp` limits it to a part of the config, and `--prune` also removes what the node holds beyond its desired config
- `acex site list | show | overview` - Sites, one site with its nodes, and how every site is doing
- `acex asset list | show`, `acex logical-node list | show`, `acex ned list | show` - The inventory and the installed drivers
- `acex oper kinds` / `acex oper show <kind> [--node-id N] [--site S]` - Operational state the drivers last collected
- `acex metrics list` / `acex metrics query <metric> [label=value ...] -r 1h --by <label> [--instant] [--stats] [--rate|--increase] [--bits]` - The metrics ACEX collects, and a query of one
- `acex version` - The version of the CLI

The `list` and `show` commands print a table. `--format json` or `--format csv` changes that, `--columns id,hostname` picks the columns, and `--no-header` leaves out the header. A node is given as an id or a hostname.

`acex node config show local <node> --dir <config_maps>` compiles the ConfigMaps in a directory on this machine for a node in the inventory. It reads the node from the API, and it needs the `acex` package installed (`pip install acex`) to compile them.

When something goes wrong, such as a wrong address, no login or a missing resource, the command prints one line on stderr and exits with 1.

## Documentation

See the [CLI page](../docs/components/cli.md) and the [main documentation](../README.md) for more information.
