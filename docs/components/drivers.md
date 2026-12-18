# Drivers (NEDs)

A NED (Network Element Driver) is a Python package that knows one kind of device: how to reach it, how its configuration reads, and how to turn that text into ACE-X's vendor-neutral model and back. Most of ACE-X works on the model and never sees a device's syntax.

## Built-in drivers

| NED id | Package | Class | OS |
|--------|---------|-------|----|
| `cisco-iosxe-cli` | `acex-driver-cisco-iosxe-cli` | `CiscoIOSXECLIDriver` | Cisco IOS XE |
| `cisco-ios-cli` | `acex-driver-cisco-ios-cli` | `CiscoIOSCLIDriver` | Cisco IOS (classic) |
| `cisco-smb-cli` | `acex-driver-cisco-smb-cli` | `CiscoSMBCLIDriver` | Cisco SMB (Catalyst 1300, CBS250, CBS350) |
| `juniper-junos-cli` | `acex-driver-juniper-junos-cli` | `JuniperJunosCLIDriver` | Juniper Junos |
| `fortinet-fortios-cli` | `acex-driver-fortinet-fortios-cli` | `FortinetFortiOSCLIDriver` | Fortinet FortiOS |
| `waystream-ibos-cli` | `acex-driver-waystream-ibos-cli` | `WaystreamIBOSCLIDriver` | Waystream iBOS |

### Naming

Every name of a driver follows from its NED id, `<vendor>-<os>-<transport>`. Each part is one word, and the vendor and OS are the values of `Vendor` and `OS` in `acex_devkit.models.platform` (`OS.cisco_iosxe` gives `cisco-iosxe`).

| What | Pattern | Example |
|---|---|---|
| NED id, and the name of the `acex.neds` entry point | `<vendor>-<os>-<transport>` | `cisco-iosxe-cli` |
| Distribution on PyPI | `acex-driver-<id>` | `acex-driver-cisco-iosxe-cli` |
| Directory | `drivers/<id>` | `drivers/cisco-iosxe-cli` |
| Import package | `acex_driver_<id with _>` | `acex_driver_cisco_iosxe_cli` |
| Module with the driver class | `driver.py` | |
| Class | `<Vendor><OS><Transport>Driver`, CapWords as PEP 8 has it, acronyms in capitals | `CiscoIOSXECLIDriver` |

One driver per package. `tests/integration/test_driver_naming.py` fails for an installed driver that breaks the pattern.

### What is read from and written to a FortiGate

| Setting | Declared with | On the FortiGate |
|---|---|---|
| Hostname | `HostName` | `config system global` |
| Contact and location | `Contact`, `Location` | `config system snmp sysinfo` |
| NTP servers | `NtpServer`: `address`, and `version` 3 or 4 | `config system ntp` |
| Syslog servers, at most four | `RemoteServer`: `host`, `port`, `transport`, `source_address` | `config log syslogd setting` to `syslogd4` |
| SNMP communities | `SnmpCommunity`: `community` | `config system snmp community` |
| SNMPv3 users | `SnmpUser`: `username`, `security_level`, `auth_protocol`, `auth_password`, `priv_protocol`, `priv_password` | `config system snmp user` |
| VLAN interfaces | `Subinterface` with the `Vlan` it takes its number from, and `FortinetFortiOSInterface` for its parent: `parent`, `role`, `allowaccess` | `config system interface`, entries of `type vlan` |
| Loopbacks | `Loopback` named `loopback<index>`, and `FortinetFortiOSInterface` for `role` and `allowaccess` | `config system interface`, entries of `type loopback` |
| FortiAnalyzer Cloud | `FortinetFortiOSFortiAnalyzerCloud` on the logging configuration: `enabled`, `upload_option` (`realtime`, `1-minute` or `5-minute`) | `config log fortianalyzer-cloud setting` |
| IPsec tunnels | `IpsecTunnel`: `ike` (`version`, `local_interface`, `remote_address`, `pre_shared_key`, `proposals`, `dh_groups`) and `child` (`proposals`, `dh_groups`, `auto_negotiate`), and `Tunnel` for the interface with the address of each end | `config vpn ipsec phase1-interface`, `config vpn ipsec phase2-interface` and `config system interface`, entries of `type tunnel` |

An account that applies a patch needs write access to these.

A patch writes what is added or changed. Nothing is removed with `unset`, which restores a factory default that a read then shows as a value: an unset hostname reads back as the model name. With prune, an NTP server that is not declared is deleted and a syslog server's setting is disabled. Every other removal is listed as not rendered and nothing is sent for it.

- Adding an NTP server moves the FortiGate from FortiGuard to its custom servers (`set type custom`). FortiOS refuses to delete the last custom server, so it stays.
- A syslog server on another port than 514 is read but not written. FortiOS asks to confirm any change to such a setting, and without a terminal the question cannot be answered; it then puts the port back to 514.
- A community string is masked in what ACEX stores, so ACEX cannot tell communities apart. A declared community counts as present when the FortiGate has any, a changed string is not noticed, and no community is removed.
- A community that ACEX adds answers no one until the hosts that may query it are added on the FortiGate. Those hosts, trap receivers and whether SNMP is enabled are not handled.
- An SNMPv3 user's passwords are masked in what ACEX stores, so a declared user counts as present when the FortiGate has one by that name, and a changed password is not noticed. A user whose protocol FortiOS does not have (3DES, AES-192) is not written at all. The hosts a user may notify are not handled. With prune, a user that is not declared is deleted.
- An interface is written with `set vdom "root"`. Only the interfaces ACEX has a syntax for are read: a VLAN and a loopback named `loopback0`, `loopback1` and so on. Physical ports, hard switches, aggregates, the tunnels FortiOS makes itself (`ssl.root`) and a loopback with any other name are left alone, and an interface is never removed: FortiOS keeps a firewall address for each interface with the role `lan` and refuses to delete an interface until it is gone. Removing one is listed as not rendered.
- `FortinetFortiOSInterface` declares an interface's role and services whole. A role it leaves out is `undefined`, and no service answers on the interface unless it is listed, so what the FortiGate has beyond that is reset. Services are kept in alphabetical order. A VLAN needs its `parent`, which is not the interface its name suggests, since FortiOS names an interface freely. On a FortiGate, a hard-switch member such as `lan1` cannot hold a VLAN: the parent is the switch, `lan`.
- The `Vlan` a subinterface is made from is only where its number comes from: FortiOS has no table of VLANs, so it is not written. A VLAN is read as the number a VLAN interface carries, so a `Vlan` with an interface on it matches, and one with none is listed as not written.
- Interfaces are in the default network instance, which is VRF 0 on a FortiGate. An interface in another VRF is not in it, and the `set vrf` line of one is not read.
- Saved enabled, the FortiAnalyzer Cloud setting makes FortiOS ask "Do you want to try to connect now? (y/n)", and a question takes away what is typed after it. So the setting is written last in a patch, and the question stays unanswered: the setting is saved all the same. The status is sent with the upload option. A setting that is not declared is left as it is, also with prune; declare `enabled=False` to turn it off. An on-premises FortiAnalyzer, with a server and a serial number, is not handled.

#### IPsec tunnels on a FortiGate

A tunnel is one `IpsecTunnel` and the `Tunnel` interface that carries it:

```python
from acex.configuration.components.interfaces import Tunnel
from acex.configuration.components.ipsec import IpsecTunnel

tunnel = IpsecTunnel(
    name="to-hq",
    ike={
        "version": 2,
        "local_interface": "wan",
        "remote_address": "198.51.100.10",
        "pre_shared_key": "example-key-0001",
        "proposals": ["aes256-sha256", "aes256gcm-prfsha384"],
        "dh_groups": [20, 21],
    },
    child={"proposals": ["aes256-sha256", "aes256gcm"], "dh_groups": [20], "auto_negotiate": True},
)
context.configuration.add(tunnel)
context.configuration.add(Tunnel(name="to-hq", index=1, ipsec_tunnel=tunnel, ipv4="198.18.0.1/32", remote_ipv4="198.18.0.2/30"))
```

A proposal is an encryption algorithm and a hash, `aes256-sha256`. The AEAD algorithms (`aes128gcm`, `aes256gcm`, `chacha20poly1305`) need IKE version 2: in `ike` they carry the hash of the key exchange, `aes256gcm-prfsha384`, and in `child` they stand alone, `aes256gcm`.

What is wrong is reported when the ConfigMap runs, all at once: a setting that is missing, an IKE version that is not 1 or 2, a peer that is not an IP address, a key of fewer than 6 characters, a proposal without a hash, an AEAD algorithm with IKE version 1, a Diffie-Hellman group FortiOS does not have, a value listed twice, and an interface address without a prefix length. The driver then checks what is particular to FortiOS before it sends anything, and lists those problems together too:

- A tunnel is named at most 15 characters, since FortiOS takes no more in an interface name, and its interface has the same name. A phase 2 is made as `<tunnel>-Phase2`.
- Two tunnels cannot go to the same peer from the same interface.
- A tunnel interface has to point at a tunnel that is in the configuration.
- A patch that writes an interface alone, for a tunnel the device does not have, is refused.

A patch for a new tunnel is sent as phase 1, phase 2 and the interface, in that order. A change sends only the lines that differ. With prune, a tunnel that is not declared is deleted: its phase 2, then its phase 1, which takes the interface with it.

Limits:

- The pre-shared key is masked in what ACEX stores. A changed key shows no difference and is not sent, in the same way as an SNMP password.
- The driver does not know the physical interfaces of the unit, so `local_interface` is checked by the FortiGate. A name that does not exist leaves nothing behind, and the apply reports the error.
- A tunnel has one phase 2, named after it. A phase 2 with another name is listed as not read, and a tunnel that already has one by another name would get a second.
- `peertype` and `net-device` are not written. On FortiOS 7.2 their defaults, `any` and `disable`, are what a tunnel normally has. Neither is the case on every version.
- With `child.dh_groups` left out FortiOS keeps its default (14 and 5). There is no way yet to turn off perfect forward secrecy.
- The web builder shows only the name of a tunnel. Its `ike` and `child` settings are set in a ConfigMap.
- Other drivers leave a tunnel and its interface out and write the rest.

On FortiOS 7.2.6 a hostname takes letters, digits, `-` and `_`, at most 35 characters. The contact refuses `" \' < > # ( )`. Contact and location take at most 255 characters. The apply of anything else fails with the unit's refusal; the other lines of the patch are still applied.

### The account a FortiGate is read with

The FortiOS driver reads with `get system status` and `show full-configuration` and changes nothing in the device: a long output is paged with `--More--`, and the driver answers the pager with a key for every page instead of switching the pager off.

- Give it an administrator that may run those two commands. Whether a profile with read access only is enough has not been tried on a real unit; the only unit it was checked on is a FortiGate-VM 7.6.8, as its administrator.
- On a unit with VDOMs, use an administrator that sees all of them (a global one). The read then holds the global part and every VDOM. An account limited to one VDOM is refused with an error, since its read would be partial.
- A read that is not whole is an error and is never stored: it must begin with the header comment (`#config-version=`), end with the closing line of the last block, hold no `--More--` and, with VDOMs, include `config global`.

### Cisco SMB switches

The driver has been checked on a C1300-48T-4G with firmware 4.1.3.36. A CBS250 or CBS350, other firmware, a stack and the names of 10G ports have not been tried on a unit.

- Turn on the SSH server (`ip ssh server`), which is off on a new switch, and give ACEX an account with privilege 15.
- What the driver applies is not saved to the startup configuration, so it is gone after a reload until someone saves it. A change is not atomic: if the switch refuses a line, the lines before it stay.
- A patch never changes or removes the address of one of the node's management connections. Nothing else on the way to the switch is protected: a changed or pruned route, uplink port or default gateway can cut ACEX off.
- A patch never removes an interface, a user or the SSH server; they are listed as not rendered. With prune, that includes every port the configuration does not declare.
- The switch's ports have no module in their names. Declare them with `module_index=0`, or they are listed as added in every diff.
- A user's password declared in clear text is written on every apply. The switch refuses a password the user already has, and with it the rest of that line, so a change of privilege alone needs a new password.
- Not understood yet: AAA with RADIUS or TACACS+, the enable password, SNMP communities with write access, SNMPv3 users and groups, the spanning tree mode and the message of the day.

### Waystream switches

The driver has been checked on an ASR7348-AC with iBOS 7.7.21-ED-R. Other models and releases have not been tried, and switches that name their ports `gigabitethernetN` are not handled.

- Give ACEX an account that can enter admin mode. If `enable` asks for a secret, store it as a `privilege_escalation` credential.
- Changes are live at once and are not saved to the startup configuration, so they are gone after a reload until someone saves them. A change is not atomic: if the switch refuses a line, the lines before it stay.
- A patch never changes the address, speed, VLANs or aggregator of the interface that holds one of the node's management connections, never shuts it down, and never removes the default route. Nothing else on the way to the switch is protected, access lists that restrict management included.
- A patch never removes a physical port, a user, a whole access list or an aggregator that still has member ports. They are listed as not rendered.
- The access ports are `ethernet1/N` (module 0 in ACEX) and the uplinks `ethernet0/N` (module 1).
- A VLAN exists only on the ports that are its members, and has no name. An aggregator's VLANs are declared as a trunk, also when there is one.
- Spanning tree is off on a port until someone adds `spanning-tree enable`, which the driver does not write. The spanning tree settings are MSTP's; the region name is not handled.
- A user's password declared in clear text is written on every apply.
- An SNMP community is given a view of the whole MIB, named `acex-all`. A community whose stored configuration is masked cannot be removed by a patch.
- Not understood yet: AAA with RADIUS or TACACS+, SNMP communities with write access, named SNMP groups, SNMPv3, DHCP snooping, and which interface an access list is attached to.

## The pieces

A driver is a few small classes tied together by one more. Their base classes are in `devkit/src/acex_devkit/drivers/base.py`.

| Class | What it does | Talks to the device? |
|---|---|---|
| `NetworkElementDriver` | Names the pieces below and the platforms the driver supports. No logic of its own. | No |
| `Transport` | Opens the session, sends commands and returns text: `open`, `close`, `get_config`, `apply`, `execute`. One instance per session, and the only part that holds device state. | Yes |
| `Codec` | Turns configuration text into the model (`parse`) and the model into text (`render`, `render_patch`). Also `normalize` and `mask`. Pure: no device, no network. | No |
| `State` | Reads operational facts into devkit models, for example `get_facts` (model, serial number, version) and `get_arp_table`. | Through the transport it is given |
| `Actions` | Runs actions on the device, for example `ping`. | Through the transport it is given |

A driver implements only the optional methods it can. Which ones it has is read off the class, so a driver never declares its capabilities by hand. Callers do not use the pieces directly; they open a `Session` (`driver.session(node, credentials)`), which runs one call at a time.

```mermaid
flowchart LR
    device[Device] -->|Transport.get_config| raw[Raw text]
    raw -->|Codec.normalize| normalized[Normalized text]
    normalized -->|Codec.parse| parsed["ParseResult: model and unmatched lines"]
    desired[Desired model] -->|Codec.render| payload[Payload]
    payload -->|Transport.apply| device
```

## Parse: what goes in and what comes out

`Codec.parse(raw, node)` takes the configuration text of a device and returns a `ParseResult` with two parts:

- `configuration` is the model, a `ComposedConfiguration`: hostname under `system`, interfaces under `interfaces`, and so on, the same for every vendor.
- `metadata` is information about the parsing. It holds `spans`, which lines made which component, and `unmatched`, a list of the lines the driver could not translate.

In the Cisco IOS driver `parse` is one line: it normalizes the text and hands it to the mapper (see below). Take this configuration:

```
interface GigabitEthernet1/0/1
 description Uplink
 no shutdown
 mls qos trust dscp
```

If the driver has a declaration for `description` and `no shutdown` but none for `mls qos trust`, the first two end up in the model and the third is kept as an unmatched line:

```
UnmatchedLine(
    line=" mls qos trust dscp",
    parents=["interface GigabitEthernet1/0/1"],
)
```

`line` is the line as the device wrote it, and `parents` are the header lines it sat under, outermost first.

An unmatched line is kept, not dropped, for two reasons. The comparison of desired and observed state would otherwise look clean while the device has settings ACE-X does not know about, so the lines travel with the node's diff and their number is part of the compliance result. And the list is a to-do list for the driver author: the most common unmatched lines are the ones to teach the driver next.

## Three forms of a configuration

A configuration exists in three forms:

- Raw: exactly what the device printed, with nothing removed. `Transport.get_config` returns it.
- Normalized: raw without the lines that change by themselves, for example the timestamp of the last change, so that two reads of the same device compare equal. `Codec.normalize` does this, and the Cisco driver parses this form.
- Parsed: the model plus the unmatched lines.

Secrets are replaced by `Codec.mask`, which returns a new text and gives the same result when it is applied twice. The rules are `RewriteRule`s in the driver's normalizer, and each one swaps a secret for `<REDACTED>`. When an agent uploads a configuration, the backend runs `normalize` and then `mask` on it and stores only the result (`DeviceConfigManager.upload_config`). The worker masks patches and command output the same way before it shows them.

## Declaring the syntax

A driver does not need a hand-written parser. It declares the syntax once, with `Block`, `Line`, `Flag` and `Dispatch` from `acex_devkit.drivers.mapper`, and a `Mapper` reads text into the model and writes the model back to text from the same declarations, so the two directions cannot drift apart. The declarations usually live in a `syntax.py`; read the docstring of `Block` in `devkit/src/acex_devkit/drivers/mapper/syntax.py` first.

Which lines to drop and which to mask are separate rules, written as `LineRule`, `BlockRule` and `RewriteRule` on a `BaseNormalizer` subclass (`acex_devkit.normalizer`).

## How a driver is found and delivered

A driver registers itself with the `acex.neds` entry point in its `pyproject.toml`:

```toml
# In a driver's pyproject.toml
[project.entry-points."acex.neds"]
cisco-iosxe-cli = "acex_driver_cisco_iosxe_cli.driver:CiscoIOSXECLIDriver"
```

- The driver's NED id is the name of its entry point, not its class name. It is stored as `ned_id` on an asset and as the NED of a ZTP method, and the backend's `NEDManager` finds the driver by it.
- A driver declares the platforms it supports with `platforms = [Platform(vendor=..., os=...)]`, and `driver.supports(asset)` checks an asset against them. `Vendor` and `OS` come from the devkit (`acex_devkit.models.platform`), so a new vendor or OS has to be added there first, together with a version scheme (`acex_devkit.os_versions`).
- The backend lists the installed drivers at `GET /api/v1/neds`, packages each one as a wheel and serves it at `/api/v1/neds/download/{filename}`. Agents and workers fetch the drivers they are missing, or have at another version, and install them with pip.

### Keeping a driver and the process that runs it in step

Agents and workers install their drivers from the backend, so they can meet a driver that was written for another version of the contract between a driver and the process that runs it. That contract is the **NED interface**: a number that devkit defines (`acex_devkit.drivers.NED_INTERFACE`) and raises only when the contract changes in a way that breaks either side.

A driver declares the interface it was written for as a number in its class body:

```python
class CiscoIOSXECLIDriver(NetworkElementDriver):
    interface_version = 2
```

Write the number, not `NED_INTERFACE`. The declaration says what the driver was written for, and a reference would follow whichever devkit the driver happens to be loaded under. The backend lists the declared number for each driver as `interface_version` in `GET /api/v1/neds`. A driver that declares none is listed with `null` and is not checked.

The interfaces so far:

| Interface | What it is | Declared by |
|---|---|---|
| 2 | The facades a driver is made of (`Codec`, `Transport`, `State`, `Actions`) and the `Session` that runs them | The Cisco IOS, Cisco SMB, Junos, FortiOS and iBOS drivers |
| 3 | Adds the action list of `acex_devkit.models.actions`: the `Actions` of a driver take the params of that list | The Cisco IOS-XE driver |

A process of interface 3 runs a driver written for 2 as it is, so a driver moves to 3 only when it uses what 3 added. A process of interface 2 cannot load such a driver, because the models it imports are not there. A test fails for a driver in this repository that declares an interface the collection agent does not run.

An agent or worker names the interfaces it can run. A driver that declares another one is not installed and not used. The process says why in its log, and what needs the driver fails with the reason, for example:

```text
NED 'cisco-iosxe-cli' not loaded: cisco-iosxe-cli v0.0.1 implements NED interface 3, this process runs 2: update this agent or worker
```

If an agent already has a driver for that NED it keeps using it and only logs the reason. If it has none, every node that needs the NED reports the reason, and the agent tries those nodes again every five minutes, so a driver that is fixed from the outside is picked up without waiting for the next full collection. A worker, which must render what the backend publishes, fails the job with the reason. When the backend serves a driver that is older than the process runs, the message says to update the API instead. A driver whose code cannot be loaded in the process, for example because a dependency is missing, is not used either, and the reason is reported the same way.

Nothing is held against a driver that declares no interface, which is what every driver served by a backend from before the number looks like, or against a process that names no interfaces. When devkit raises `NED_INTERFACE`, the collection agent and the worker have to be changed to run the new interface (`SUPPORTED_NED_INTERFACES`). Their tests fail until they are.

## Errors

A transport should raise the devkit's exceptions, not the library's, so that callers handle one set whatever library the driver uses: `AuthenticationFailed`, `ConnectionTimeout` and `ConnectionError` for the connection, `ConfigurationError` for a rejected change, and `DriverException` as the base of them all (`acex_devkit.exceptions`).

## Writing a new driver

1. Read `devkit/src/acex_devkit/drivers/example_ned.py`, a small NED that runs against a fake device, and then the Cisco IOS-XE driver in `drivers/cisco-iosxe-cli/`: `transport/transport.py`, `normalizer.py`, `syntax.py`, `state.py` and `codec.py`.
2. Make a package with the same layout, named as in [Naming](#naming), and register it with the `acex.neds` entry point.
3. Write the transport, then the normalizer rules, then the syntax declarations. Test the codec with text files and the transport against something that speaks the protocol (the repository's `mock-device/` is one), so that no test needs a real device.
4. Declare the platform, and add the vendor, OS and version scheme to the devkit if they are new.
5. Add the package to the CI matrices, the README and the cross-package integration test, the way the existing drivers are.
