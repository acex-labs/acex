<!--
The product's highlights: what Settings > What's new shows first.

Written together when a release is cut, one entry per feature that people who use or run ACEX
would recognise, in their words ("ZTP for Cisco switches"). Newest first. The format:

    ## 2026-10-15 ZTP for Cisco switches

    One or two sentences, at most 400 characters. No versions, package names or ticket numbers.

`python scripts/changelog.py brief` collects what changed since the newest entry, for whoever
writes the draft, a person or an assistant. `python scripts/changelog.py validate` checks this file.
Nothing is compiled: an edit that is merged is live in the next image.
-->

## 2026-12-22 Decide who may do what, down to each route

Every route of the API now asks for a permission, so your identity provider decides what each person, service and agent may read, change or run. Roles are made from permissions, and `/auth/me` shows what a token holds.

## 2026-12-22 The AI assistant acts within limits you set

The assistant no longer uses a person's own login. It acts as itself, for that person, with at most what the person may do and what its role in your identity provider allows. The audit log names the client every entry came through.

## 2026-12-22 AI clients can log in to the MCP server by themselves

Tools such as Claude or Cursor are told where to log in when they connect, and sign in with the person's account instead of a pasted token.

## 2026-12-21 Assess a vulnerability, and see when NVD has changed it

A vulnerability is untriaged or assessed as remediate, not applicable or exception, and every assessment has a rationale. When NVD changes a vulnerability after it was assessed, it comes back as Updated until you assess it again. "Seen" and "Risk accepted" are gone. Only what changed is matched again against your devices.

## 2026-12-21 See your roles and permissions

**Profile** in the user menu shows your details, sets the time zone times are shown in, and lists every permission with what it allows and which of your roles give it. Times are written the same way everywhere, in your time zone.

## 2026-12-18 See the network's live health, from the dashboard down to a node

The dashboard shows how many nodes are down and how many hardware faults and interface issues there are, and a site on the map opens with its nodes and what is wrong. A site's page and a node's page open with their live state: interfaces, CPU, memory, and each power supply and fan over the day.

## 2026-12-18 Change a FortiGate's configuration from ACEX

ACEX can now write to a FortiGate, not only read it: hostname, contact, location, NTP and syslog servers, SNMP communities and SNMPv3 users, VLAN interfaces and loopbacks, FortiAnalyzer Cloud logging and IPsec tunnels. What FortiOS would refuse in a tunnel is listed before a line is sent. A changed pre-shared key is not noticed.

## 2026-12-18 A configuration change opens as a diff

Press a change in a site's or node's latest changes to see what changed compared with the revision before it, and whether it was applied through ACEX or made outside it.

## 2026-12-18 Choose who may read the logins telemetry uses

The logins a telemetry agent polls its nodes with, and the login the Grafana datasource uses for InfluxDB, can be read only by accounts with a permission of their own. Where permissions are enforced, give it to the telemetry agent and the Grafana sync before you upgrade.

## 2026-12-18 See when a job failed on a node's login

A job that fails because the device rejected the login, because the account cannot reach configuration mode or because the device refuses its commands now says so, on the job and for each node of a run, so it can be told from other failures.

## 2026-12-18 Waystream switches can be brought up with ZTP

A Waystream iBOS switch that boots from the network asks for its configuration with BOOTP or DHCP, is given a bootstrap login and SSH, and goes on through ZTP like any other switch. How a real switch reads the boot file name is not checked yet.

## 2026-12-18 Send feature requests, and bug reports to a webhook

The bug report form takes feature requests too and says why a report could not be sent. A report can also go to any system with a webhook, as JSON, and long reports now reach Slack instead of being refused.

## 2026-12-11 Regions divided into availability zones

A region can be divided into availability zones, such as data centres or power feeds. A site is placed in a region directly or in one of its zones, and the node lists can be filtered on the zone.

## 2026-12-11 Grafana dashboards from the whole network down to one interface

The dashboards ACEX makes are levels to look at the network from: Global, Region, Site, Node and Interface, each a summary of the one under it with links down. The network overview shows telemetry coverage, nodes exposed to critical CVEs, full and flapping links, and how compliance and shadow changes move over the week.

## 2026-12-11 Interfaces, CPU, memory, fans and power supplies over SNMP

The telemetry agents collect every interface's traffic, errors and status, and CPU, memory, fans and power supplies, for Cisco IOS, IOS-XE and NX-OS and for FortiGate. Each node's health is summed up once a minute.

## 2026-12-11 See who created and last changed an object

Assets, sites, regions, logical nodes, credentials, agents and management connections show who created them and who last changed them, and when.

## 2026-12-07 See how much ACEX is used

With the audit log kept in the database, Activity > Usage shows how many people used ACEX per day and week, and which pages and functions they used most, without naming anyone. An administrator switches on what is recorded.

## 2026-12-07 Filter the lists on several values

Nodes, sites, logical nodes and assets have a Filters tab, where a filter takes several of the values that exist. A filtered list can be shared as a link.

## 2026-12-07 Waystream switches

ACEX can reach a Waystream iBOS switch over SSH, read its configuration, compare it with the one you declare and apply the difference. Secrets are masked before a configuration is stored. It is checked on one ASR7348-AC; the other models are declared but not tried.

## 2026-12-07 See which vulnerabilities affect you

ACEX loads the CVEs of the operating systems your nodes run and says for each whether it affects you, with the number of assets, or does not apply to your versions and models. Mark a CVE as seen or acknowledge it with an assessment: remediate, not applicable, risk accepted or exception. You can add platforms to load CVEs for.

## 2026-12-07 Cisco Business switches

ACEX can reach a Cisco Business switch (Catalyst 1300, CBS250, CBS350) over SSH, read its configuration, compare it with the one you declare and apply the difference. Secrets are masked before a configuration is stored.

## 2026-12-07 An audit log of who did what

The audit log lists who started, queued again, cancelled and deleted jobs, and who decided what about a vulnerability, filtered by person, action, subject and time. Reading it and accepting a risk each need a permission of their own.

## 2026-12-02 See the merge requests that wait

ACEX shows a notice when a merge request is opened into the branch that a site's git repository follows, and a count in the sidebar lists the ones that wait, site by site, with a link to GitLab. It covers the merge requests sent from ACEX and the ones opened by hand.

## 2026-11-30 The network as the devices see it, on one map

Observe > Topology draws the links between nodes as the devices report them over LLDP and CDP, for the whole network, some regions or one site, and by node, site or region. Move things where you want them and save: everyone sees the same layout.

## 2026-11-30 Troubleshoot from the device

Standard Actions can read the MAC address table, the ARP table, routes and interface status of a Cisco IOS or IOS XE device and run a traceroute from it, and read the running config with secrets masked. The AI assistant uses the same actions to check live state step by step.

## 2026-11-30 Say who may run commands on devices

Running commands on devices, reading what they answered and connecting a worker can each require a permission. Roles are made in your identity provider, each of the permissions it should hold, and the check is switched on in steps: off, then logging who would be refused, then enforcing.

## 2026-11-30 A merge request from ACEX, and a push that syncs at once

The code that the Config Translator, the Builder and Reconcile generate can be sent to a GitLab repository as a merge request, in the folder you choose. And a git host can tell ACEX the moment a branch has a new commit, so what is merged is in place in seconds. Both are set on the repository under Settings > Git Repositories.

## 2026-11-30 The AI assistant on Azure OpenAI

The AI assistant can run on Azure OpenAI, also behind a gateway, signing in with Entra ID instead of an API key, and on reasoning models that need the newer protocol to use tools.

## 2026-11-30 SNMP at a glance in Grafana

The Grafana dashboards that ACEX generates include an SNMP overview: how many nodes answered lately, their uptime, and when a node was not polled. A dashboard now appears only when an agent measures what it shows, so no board sits empty.

## 2026-11-25 One git repository for each site

A git repository can be limited to one site, so each site of a customer works from a repository of its own that cannot change another site's devices. Set the site when you add the repository under Settings > Git Repositories.

## 2026-11-25 Choose who may read a device login

Reading a stored device login in the clear can require a role. It starts switched off, then logs who would be refused, then enforces, so people and agents can be given their role before anything is refused.

## 2026-11-25 Workers in a customer's network, over TLS

A worker that runs in a customer's network can reach its broker through a TLS entrance that asks for a client certificate, with a renewed certificate picked up without a restart.

## 2026-11-25 Pick the site in a filter, and say whether all or any must match

The filter rows of the Config Builder, Reconcile and the Config Translator offer the site and the other node attributes as a choice. With several filters, a node now has to match all of them, or any one if you choose Any.

## 2026-11-24 ZTP discovers and provisions Cisco switches again

A Cisco switch that fetches its ZTP bootstrap is logged in to, identified and listed for approval again, and an approved switch gets its full configuration pushed. A device that has not applied its bootstrap yet is tried again for up to ten minutes.

## 2026-11-24 See which nodes the collection agent cannot reach

A node the collection agent could not collect on its last try gets a red label with the reason: unreachable, login failed, privilege level, SSH algorithm and more. The node and the agent show since when and how many attempts in a row, and the Nodes list can be filtered on it.

## 2026-11-24 Software compliance, asset by asset

Compliance > Software lists every asset with the version it runs and its status: not allowed, unknown version, no policy, accepted or golden. Filter by status, site or region, search and sort, and share the view through the address.

## 2026-11-24 Choose the columns of the Nodes list

Configure Table on the Nodes list picks the columns and their order, including the new collection columns. The choice is kept in the browser.

## 2026-11-24 No duplicate assets, hostnames or nodes

The inventory refuses an asset with a serial number that already exists, a logical node with a hostname that already exists and a second node on the same logical node or asset. The forms say which record is in the way and link to it.

## 2026-11-24 A first driver for FortiGate

ACEX can reach a FortiGate over SSH and read its configuration, so a FortiGate can be collected like the other devices. Changing its configuration comes later.

## 2026-11-24 MikroTik, Waystream and Cisco Business devices can be added

MikroTik RouterOS routers and switches, two Waystream iBOS switches and Cisco Catalyst 1300 switches can now be created as assets, with their hardware models. There is no driver for them yet.

## 2026-11-13 A driver for Cisco IOS devices

Devices that run classic IOS now have a driver of their own, next to the one for IOS-XE. It reads what IOS prints in its own way, such as ACL entries without sequence numbers, numbered access lists, port-fast on access ports and device tracking. An asset uses it when its driver is set to the new one.

## 2026-11-12 Compliance for the whole installation

ACEX measures every node's configuration against what it should have, and every asset's software against the versions you approve. The new Compliance section ranks the best and the worst sites and lists every region, the dashboard shows both figures, and a site's Compliance tab breaks them down per node and per asset.

## 2026-11-12 Approve software versions per vendor or hardware model

Administrators approve the software versions a vendor or hardware model may run and mark one as golden for each operating system, the version to aim for. A model's own versions beat its vendor's, and a device running anything else is reported as not allowed. Settings > Hardware Models chooses which models can be named.

## 2026-11-12 Search the whole inventory from the dashboard

Type in the search field on the dashboard to find nodes, logical nodes, sites, regions, assets, asset clusters and contacts. A node is also found by its management IP address or by the serial number of its asset. Choosing a hit opens it.

## 2026-11-12 ConfigMaps can be loaded from a git repository

Add a git repository under Settings > Git Repositories and ACEX loads the ConfigMaps in it, checks the branch every 30 minutes and loads new commits. A commit with a file that fails to import is not loaded, and the repository shows which file failed.

## 2026-11-12 VLANs and VTP settings are collected from Cisco switches

When ACEX reads a Cisco switch's configuration it now also reads the VTP settings and the VLANs, so they are part of what is compared with the desired configuration.

## 2026-11-09 Run commands and pings on many nodes at once

Choose a list of nodes, run a command or a ping on all of them and read each node's answer as it comes in. Steps can be chained into a workflow, where each step runs on its own nodes and later steps use what earlier ones found.

## 2026-11-09 Apply the configuration of many nodes from a reviewed plan

Pick a part of the configuration, such as the NTP servers. ACEX reads each node live and shows the exact lines that would change, and you apply the plan to the nodes you choose. 

## 2026-11-09 ZTP, Zero touch provisioning

Onboarding unconfigured using DHCP parameters. Complete safe onboarding workflow based on serial number. Discovered devices are acked manually before they receive any configuration to prevent spoofing attacks. 
ZTP flow applies all desired configuration to new devices. If Assets is not defined before, they will be automatically created.

## 2026-11-09 See compliance and how fresh each node's configuration is

Sites show compliance on the Overview and per node on a Compliance tab, and every node says when its configuration was last collected from the device and when it was last changed.

## 2026-11-09 CVE tracker

Initial functionality of the CVE tracker. Connect with your api key from nist.gov and download CVE:s for selected filter and fetch details. More functionality is on the roadmap.

## 2026-11-09 Release notes and versions are part of the product

Settings > What's new shows the highlights, what is planned and the notes of every release. Settings > About lists the version and build of every component, including each agent.

## 2026-10-15 The backend's settings use ACEX_* names

Every backend setting now has a name of the form ACEX_<SECTION>_<FIELD>. The old names are no longer read, so an installation must rename them before upgrading.

## 2026-10-15 ZTP for Cisco switches

A new, unconfigured Cisco switch can download its bootstrap from ACEX and be given its rendered configuration. The web interface has a ZTP section for following it.

## 2026-09-30 Nodes have an admin status and a provisioning status

A node's state is split in two: whether it is meant to be in service (planned, active, decommissioned) and how far provisioning has come. Tables, filters and agent match rules use both.

## 2026-09-25 Monitoring copes with nodes that cannot be rendered

A node that cannot be rendered no longer breaks a telemetry agent's configuration, and the agent's page shows which nodes were covered and which were not.

## 2026-09-15 Supported hardware and operating systems are declared

Assets must use a supported vendor and operating system, and the supported vendors, hardware models and operating systems can be listed.

## 2026-09-10 An MCP server that reads as the signed-in user

AI assistants sign in and read devices, intended and collected configuration, drift and cabling as the signed-in user. The earlier tool set is replaced.

## 2026-09-10 The AI assistant shows its steps and opens pages

The assistant shows the steps it takes and can offer a button that opens the page you asked about. Requests fall back to another provider or model when one fails.

## 2026-09-08 Manage sites, regions, nodes and assets in the web interface

Sites, regions, logical nodes, assets and nodes can be created, edited and deleted from the web interface, with links between a node and its asset and logical node.

## 2026-09-08 Report a bug from any page

Anyone can report a bug from any page, with a severity and steps to reproduce. Reports are delivered to Slack and Azure DevOps when those are configured.

## 2026-08-27 Import nodes, assets, sites and regions from CSV

Nodes, assets and management connections, and sites and regions, can be imported from CSV files.

## 2026-06-11 Port layouts for 119 Cisco hardware models

Interface names for stacked and modular Cisco switches are built per hardware model, with port layouts for 119 models.

## 2026-05-05 Grafana is kept in step with ACEX

An agent creates the datasources and dashboards ACEX generates in a Grafana instance and removes dashboards that were removed from ACEX.

## 2026-05-01 Juniper Junos devices

ACEX renders Junos configuration as set commands and applies it over SSH. Reading a device's configuration back was not yet supported in the first version.
