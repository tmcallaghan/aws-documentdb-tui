# aws-documentdb-tui

Manage your Amazon DocumentDB clusters without leaving the terminal.

**aws-documentdb-tui** is a fast, keyboard-driven terminal UI for Amazon DocumentDB. See every
instance-based and elastic cluster in a region at a glance, drill into instances and shards with
live CloudWatch metrics, start and stop clusters safely, and estimate what each cluster costs per
month — all from SSH sessions, jump boxes, or your laptop.

```
                                                                                                                            ─────────── Estimated Monthly $ ────────────
 Cluster ID     Type            Status     Engine  Instances  Storage (GB)  Storage Type  Parameter Group   PG Status       Instance  Storage       IO   Backup    Total
 analytics      Elastic         active     —              12         842.5  —             —                 —                  4,625      253        0        0    4,878
 orders-prod    Instance-based  available  8.0.3           3       1,204.7  iopt1         default.docdb8.0  in-sync            1,330      361        0        5    1,696
 reporting-dev  Instance-based  stopped    5.0.2           1          18.3  standard      default.docdb5.0  pending-reboot       202        2        4        0      207
 sessions       Instance-based  starting   8.0.3           2           0.6  iopt1         default.docdb8.0  in-sync              595        0        0        0      595
```

*(Example data. In the app, statuses are color-coded and the cost columns appear after pressing `p`.)*

## Highlights

- **One view of every cluster** — instance-based and elastic clusters together, with status,
  engine, instance count, storage used, storage type, and parameter group and its status.
- **Sort any table by any column** — clusters, instances, and shards, including by estimated
  cost; pick a column with `o` or click its header.
- **Find** — `f` shows only the rows containing every word you type, in any column, with the
  matches highlighted.
- **Status at a glance** — running clusters, instances, and shards are green, stopped ones red,
  and anything in transition (starting, stopping, modifying, …) yellow.
- **Instance-level detail** — per-instance CPU, connections, replica lag, read/write IOPS, and
  serverless capacity, plus cluster endpoints, ARN, backup retention, and serverless scaling.
- **Parameter groups** — view a cluster's parameters, compare them side by side with any other
  parameter group of the same family (differences highlighted), and switch the cluster to it.
- **Elastic cluster detail** — shard configuration and per-shard storage, primary/replica CPU,
  and replica lag.
- **Safe start/stop and reboot** — checks the cluster's or instance's *live* status first and
  asks before acting, with "No" as the default. An opt-in unsafe mode skips the question for when
  you mean it.
- **Start/stop progress and timing** — after a start or stop, the cluster and its instances or
  shards are checked in the background every 10 seconds until done, with a running "op secs"
  timer (minutes:seconds) of how long it took.
- **Recent events** — a cluster's or instance's events from the last day, going back up to 14
  days a day at a time.
- **Estimated monthly cost** — per-cluster instance, storage, I/O, and backup estimates from
  current AWS list prices and 30 days of CloudWatch usage.
- **Read-friendly anywhere** — colors chosen to stay readable in 16-, 256-, and true-color
  terminals. Built on [Textual](https://github.com/Textualize/textual), which runs on Linux,
  macOS, and Windows.

## Install and run

Requires Python 3.9 or newer (developed and tested on Python 3.13).

```bash
git clone https://github.com/tmcallaghan/aws-documentdb-tui.git
cd aws-documentdb-tui
pip install -e .
docdb-tui
```

You can also run it without installing the `docdb-tui` command: from the repository root,
`pip install -r requirements.txt` then `python -m src.main`.

### Command-line options

Both options are **optional**. With neither, the tool uses your default AWS profile and the
region configured for it in `~/.aws/config`.

| Option | Why you'd use it | When omitted |
|---|---|---|
| `--profile NAME` | Use a different named profile from `~/.aws/config` / `~/.aws/credentials` — for example another account or role — without changing your environment. A profile given this way also takes precedence over credentials in environment variables. | The profile named by the `AWS_PROFILE` environment variable, otherwise `default`. Credentials come from the standard AWS credential chain, so environment variables (`AWS_ACCESS_KEY_ID`, …), SSO, or an EC2/ECS instance role also work. Without `--profile`, credentials in environment variables take precedence over the profile's, even when `AWS_PROFILE` is set. |
| `--region NAME` | Look at clusters in a region other than your profile's default. Each run shows one region. | The `region` set for the profile in `~/.aws/config` (or `$AWS_CONFIG_FILE`). If the profile has no region, `AWS_DEFAULT_REGION` is used. |

The region is chosen in this order: `--region`, then the profile's `region` in `~/.aws/config`,
then `AWS_DEFAULT_REGION`. The config file deliberately wins over `AWS_DEFAULT_REGION`. Note that
`AWS_REGION` is **not** read. If no region is found, or `--profile` names a profile that doesn't
exist, the tool exits with an explanation instead of starting:

```
Failed to create AWS session: no AWS region configured; set 'region' in ~/.aws/config or pass --region
```

Examples:

```bash
docdb-tui                                   # default profile and its region
docdb-tui --region eu-west-1                # default profile, another region
docdb-tui --profile prod                    # the "prod" profile and its region
docdb-tui --profile prod --region us-west-2 # both
```

## Screens

### Clusters (main screen)

Lists every DocumentDB cluster in the region — instance-based and elastic — sorted by name.
Other engines that share the same API (Neptune, Aurora) are excluded.

| Column | Instance-based | Elastic |
|---|---|---|
| Status | Cluster status, color-coded | Cluster status, color-coded (`active` = running) |
| op secs | How long the [last start/stop](#start-and-stop-progress) took, or has taken so far (yellow while running); `—` if none this run | Same |
| Engine | Engine version | — |
| Instances | Number of instances | Shards × instances per shard |
| Storage (GB) | Latest `VolumeBytesUsed` (last 6 hours) | Sum of each shard's latest `VolumeBytesUsed` (last 14 days, so stopped clusters still show a size) |
| Storage Type | `standard` or `iopt1` (I/O-Optimized) | — |
| Parameter Group | Cluster parameter group | — |
| PG Status | Parameter group status: `in-sync` (green) when every instance is, otherwise the out-of-sync statuses such as `pending-reboot` (yellow); `—` with no instances | — |

Press `Enter` to open a cluster, `p` to add [estimated monthly costs](#estimated-monthly-cost), and
`v` to see the highlighted cluster's [events](#events). The list starts [sorted](#sorting) by
cluster ID.

### Instance-based cluster detail

An info panel (alphabetical): ARN, backup retention, cluster name, created time (UTC), endpoint,
engine, instance count, parameter group and its status, reader endpoint, region, serverless DCU
range (when the cluster has a serverless scaling configuration), status, storage used, storage
type, type, and op secs ([last start/stop time](#start-and-stop-progress)).

Below it, one row per instance:

| Column | Source |
|---|---|
| Instance, Status, Role, AZ, Instance Class | DocumentDB API (Role is Writer or Reader; AZ is the instance's Availability Zone, e.g. `us-east-1c`) |
| PG Status | The instance's cluster parameter group status, e.g. `in-sync` (green) or `pending-reboot` (yellow) |
| CPU %, Connections, Replica Lag (ms), Read IOPS, Write IOPS | Latest 5-minute CloudWatch average from the last hour |
| DCU/Util % | Serverless instances only: current DCUs / DCU utilization %, e.g. `5.0/2.0` |

Values show `—` when there's no recent data — for example a stopped cluster, replica lag on the
writer, or DCUs on a provisioned instance.

Press `p` to [view, compare, and switch the cluster's parameter group](#parameter-groups), `e` to
[reboot the highlighted instance](#rebooting-instances), and `v` to see the highlighted
instance's [events](#events). Instances start [sorted](#sorting) by role, writer first, then by
instance ID.

### Elastic cluster detail

An info panel (alphabetical): ARN, backup retention, cluster name, created time (UTC), endpoint,
instances per shard, region, shard capacity (vCPUs), shard count, status, type, and op secs
([last start/stop time](#start-and-stop-progress)).

Below it, one row per shard: shard ID, status, storage (latest value from the last 14 days),
and primary CPU %, replica CPU %, and replica lag (latest 5-minute average from the last hour).
There's no AZ column: the elastic cluster API and its CloudWatch metrics don't say which
Availability Zone a shard or its instances are in. There are no [events](#events) either.

## Keys

| Key | Where | Action |
|---|---|---|
| `↑` `↓` | Tables | Move the highlight |
| `Enter` | Clusters | Open the highlighted cluster |
| `Esc` | Detail screens | Back to the cluster list (with a [find](#find) active, clears it first) |
| `r` | Any screen | Refresh |
| `s` | Any screen | Start a stopped cluster or stop a running one, after confirming |
| `S` | Any screen | Same as `s`, but skips the confirmation **only in unsafe mode** |
| `e` | Instance-based cluster detail | Reboot the highlighted instance, after confirming (**in unsafe mode, without confirming**) |
| `u` | Any screen | Toggle unsafe mode (off at every launch) |
| `p` | Clusters | Estimate monthly costs, after confirming |
| `p` | Instance-based cluster detail | View and compare parameter groups |
| `c` | Parameter group popup | Pick another parameter group to compare with (`Enter` compares) |
| `a` | Parameter group popup | Switch the cluster to the compared group, after confirming |
| `Esc` | Parameter group popup | Stop comparing; with no comparison showing, close the popup |
| `v` | Clusters | Events for the highlighted cluster |
| `v` | Instance-based cluster detail | Events for the highlighted instance |
| `o` | Tables | [Sort](#sorting) by a column picked from a list |
| `O` | Tables | Reverse the sort |
| Click a header | Tables | Sort by that column; click again to reverse |
| `f` | Tables | [Find](#find) rows containing the words typed (`Enter` finds, `Esc` cancels) |
| `Esc` | Clusters | Clear the find |
| `+` `-` | Events popup | Look back 24 hours more or less (1 to 14 days) |
| `Esc` | Events popup | Close it |
| `q` | Clusters | Quit |

In confirmation dialogs: `y` = Yes, `n` or `Esc` = No, `←` `→` move between the buttons, and
`Enter` presses the highlighted one ("No" is highlighted by default).

The footer lists the main keys for the current screen (`Enter`, `S`, `O`, and the dialog keys aren't shown there).

## Sorting

The cluster, instance, and shard tables can be sorted by any column. Press `o` to pick a column
from a list (`Enter` sorts; picking the column already sorted by reverses it), `O` to reverse the
current sort, or click a column header (click again to reverse). The sorted column's header shows
▲ (ascending) or ▼ (descending).

- Numbers sort by value, not as text. IDs, engine versions, and parameter group names put
  numbers in order too (`ddb-2` before `ddb-10`, `5.0.0` before `10.0.0`); shard IDs, which are
  hex UUIDs, sort character by character.
- `—` (no value, such as CPU on a stopped instance) always sorts last, in either direction.
- With [estimated costs](#estimated-monthly-cost) showing, each cost category (Instance, Storage,
  IO, Backup, Total) can be picked separately with `o`; clicking the cost header sorts by Total.
- The highlighted row stays highlighted when the order changes, and the sort stays through
  refreshes and when you leave a screen and come back (until you quit).

## Find

Press `f` on any screen to find rows in its table: clusters, instances, or shards. Type one or
more words and press `Enter`; `Esc` cancels and keeps the current find. The popup starts with the
current find, selected, so typing replaces it.

- A row shows if **every word** appears somewhere in it, each in any column (`reader stopped`
  finds stopped readers). Case doesn't matter, and words are plain text, not patterns.
- Every column of the table is searched, as shown on screen (`1,234`, not `1234`), including
  op secs and, once calculated, the estimated cost columns. The info panels above the instance
  and shard tables aren't. (A running op secs is checked when the find runs or the table is
  redrawn, not on every one-second tick.)
- Matches are highlighted, black on light blue.
- The table title shows the find and how many rows match, e.g.
  `Instances   find: "reader" (2 of 3)`; with no find, just the title.
- The highlighted row stays highlighted if it still shows; otherwise the first row is.
- Sorting, refreshing (`r`), and background status updates during a
  [start or stop](#start-and-stop-progress) keep the find: a cluster found by `stopping` drops out
  once it has stopped.

To stop finding, press `Esc` (on a detail screen, the first `Esc` clears the find and the next
goes back; the footer shows which), or press `f` and `Enter` with nothing typed.

The cluster list keeps its find while you visit a detail screen. Detail screens start with no
find each time you open them.

## Starting and stopping clusters

Press `s` on a cluster (in the list or on its detail screen). The tool first fetches the
cluster's **current status from AWS** — the screen may be out of date — and then:

| Live status | What happens |
|---|---|
| `stopped` | Asks "Are you sure you want to start cluster *name*?" |
| `available` (or `active` for elastic clusters) | Asks "Are you sure you want to stop cluster *name*?" |
| Anything else (`starting`, `stopping`, `modifying`, …) | Explains why the cluster can't be started or stopped right now |

The question defaults to **No**.

### Start and stop progress

After a start or stop, the tool checks **just that cluster** in the background every 10 seconds:
its status and the status of each of its instances (or shards, for elastic clusters). The rest of
the screen isn't reloaded, and the keys keep working while it checks. The new statuses show (in
yellow while transitioning) on the cluster list and on the cluster's detail screen.

The **op secs** column (cluster list) and line (detail screens) shows how long the operation has
taken, as minutes:seconds (`07:42`; past an hour the minutes keep counting, `75:03`):

- It starts when AWS accepts the start or stop, and counts up in yellow while it runs.
- It stops when the cluster **and every instance or shard** reach `available`/`active` (start) or
  `stopped` (stop). A cluster can be `available` while a reader is still starting, so the timer
  keeps going until that reader is done too. Because of the 10-second check, the time can be up to
  10 seconds longer than the operation.
- A notification says when it's done, e.g. "Stopped cluster prod in 07:42 (now stopped)".
- The time stays until the next start or stop of that cluster (which starts a new timer) or until
  you quit. It's `—` for clusters not started or stopped in this run.

If a check fails (for example throttling), you're told once and it keeps trying.

### Unsafe mode

Press `u` to turn on unsafe mode. The header turns red and reads
`UNSAFE MODE: S starts/stops and e reboots without confirmation`, and the footer shows
`u Unsafe: on`. While it's on:

- Capital `S` starts or stops the highlighted cluster without asking. Lowercase `s` always asks.
- `e` reboots the highlighted instance without asking. There's no separate key for this: in
  unsafe mode, `e` itself skips the question.

Everything else still applies: the live status check, the explanation for statuses that don't
allow the action, and a warning notification confirming what was done. Unsafe mode is off every
time the tool starts.

## Rebooting instances

Press `e` on an instance-based cluster's detail screen to reboot the instance highlighted in the
instance table (move the highlight with `↑` `↓`). Rebooting restarts the instance's database
engine, for example to apply parameter group changes. The tool first fetches the instance's
**current status from AWS**, and then:

| Live status | What happens |
|---|---|
| `available` | Asks "Are you sure you want to reboot instance *name*? It is unavailable while it reboots." For the writer, it adds that the cluster can't accept writes until it's back. |
| Anything else (`rebooting`, `stopped`, `modifying`, …) | Explains why the instance can't be rebooted right now |

The question defaults to **No**; in [unsafe mode](#unsafe-mode) it isn't asked. On "Yes" the tool
reboots the instance without a forced failover and refreshes the instance table, where the
instance shows `rebooting` in yellow (press `r` to check again).

## Events

Press `v` to see recent events:

- On the **cluster list**, for the highlighted cluster (for example "DB cluster started" or
  "Updated to use DBParameterGroup …").
- On an **instance-based cluster's detail screen**, for the instance highlighted in the instance
  table (for example "DB instance shutdown" and "DB instance restarted" after a reboot).

A popup lists the events from the **last 24 hours**, newest first, with their time (UTC),
categories (`—` when AWS gives none), and message. Press `+` to look back 24 hours more and `-`
for 24 hours less. The list reloads each time, from 1 day up to the 14 days of events that
Amazon DocumentDB keeps. `Esc` closes the popup.

Events cover instance-based clusters and their instances only. Amazon DocumentDB doesn't record
events for elastic clusters or their shards, so `v` on an elastic cluster (in the list or on its
detail screen) just says so.

## Parameter groups

Press `p` on an instance-based cluster's detail screen. The tool looks up the cluster's current
cluster parameter group live from AWS and opens a popup listing its parameters, sorted by name,
with their values (`—` when the group sets no value).

**Comparing.** Press `c` to pick a parameter group to compare with. A list pops up with every
other parameter group in the region that the cluster can use, meaning the ones in the same family
as its current group (for example `docdb8.0`), sorted by name. Scroll with `↑` `↓` and press
`Enter` on one to add its values as a second column. Parameters whose values differ are
highlighted in yellow in both columns, and the line below the table counts them, e.g.
`1 of 10 parameters differ`. Press `c` again to compare with a different group.

`Esc` in the list cancels it, and `Esc` while comparing stops comparing. Either way, you're back
to just the current group's parameters.

**Switching.** Press `a` to switch the cluster to the compared group. The tool asks first, with
"No" as the default (unsafe mode doesn't skip this question). On "Yes" it calls `ModifyDBCluster`
with the new group, closes the popup, and refreshes the detail screen. Things to know:

- The change is made right away. The tool doesn't set `ApplyImmediately`, so any other
  modifications waiting for the cluster's maintenance window stay there.
- Parameters whose apply method is `pending-reboot` (all static parameters, and many dynamic
  ones) take effect on an instance only after it's rebooted. Until then, the instance's
  **PG Status** shows `pending-reboot` in yellow, and so does the cluster's PG Status on the main
  screen. Reboot each instance with `e` (see [Rebooting instances](#rebooting-instances)).
- If AWS rejects the change (for example, because the cluster's current state doesn't allow
  modifications), the tool shows AWS's error, the popup stays open, and the cluster is unchanged.

With no comparison showing, `Esc` closes the popup without changing anything.

## Estimated monthly cost

Press `p` on the cluster list and confirm. The tool fetches current on-demand list prices for the
region from the AWS Price List API and 30 days of usage from CloudWatch, then adds five columns
under an **Estimated Monthly $** header: Instance, Storage, IO, Backup, and Total (whole dollars).
The calculation runs in the background; the screen stays usable.

| Category | Instance-based clusters | Elastic clusters |
|---|---|---|
| Instance | Each instance's hourly price for its class *and* storage type (I/O-Optimized instances cost more) × 730 hours. Serverless instances: average DCUs over the last 30 days × 730 hours × the DCU-hour price. | Shards × instances per shard × vCPUs per instance × 730 hours × the vCPU-hour price |
| Storage | Current storage × the GB-month price for its storage type | Current storage × the elastic GB-month price |
| IO | Standard storage: billed read + write I/Os over the last 30 days, scaled to a month, × the per-request price. I/O-Optimized: $0. | $0 — I/O is included in elastic vCPU pricing |
| Backup | Average of `TotalBackupStorageBilled` over the last 30 days (already excludes the free allowance) × the backup GB-month price | Manual snapshots beyond the free allowance of 100% of the cluster's storage, × the backup GB-month price |

Things to know:

- **Clusters are priced as running all month**, even if they're stopped right now — the estimate
  is the cost of the cluster as configured. (DocumentDB automatically restarts instance-based and
  elastic clusters that have been stopped for 7 days.)
- A month is **730 hours**, the same convention AWS pricing examples use.
- **On-demand list prices only.** Reserved instances, savings plans, free trials, CPU credits
  (`db.t3`/`db.t4g`), extended support, data transfer, and global-cluster replicated writes are
  not included.
- When a cluster has less than 30 days of usage data, the available days are scaled up to a month.
- The elastic API doesn't report snapshot sizes, so each manual snapshot is assumed to be the
  cluster's current size.
- If a category can't be estimated, it shows `—`, that row's Total gets a `*` (it covers only the
  categories that could be estimated), and a notification explains why.
- Costs stay on screen through refreshes. Press `p` again to recalculate.

## IAM permissions

The full feature set needs the following 16 actions. Amazon DocumentDB instance-based clusters use
the `rds:` IAM prefix; elastic clusters use `docdb-elastic:`.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ViewClustersAndMetrics",
      "Effect": "Allow",
      "Action": [
        "rds:DescribeDBClusters",
        "rds:DescribeDBInstances",
        "docdb-elastic:ListClusters",
        "docdb-elastic:GetCluster",
        "cloudwatch:GetMetricData",
        "rds:DescribeEvents"
      ],
      "Resource": "*"
    },
    {
      "Sid": "StartStopClusters",
      "Effect": "Allow",
      "Action": [
        "rds:StartDBCluster",
        "rds:StopDBCluster",
        "docdb-elastic:StartCluster",
        "docdb-elastic:StopCluster"
      ],
      "Resource": "*"
    },
    {
      "Sid": "RebootInstances",
      "Effect": "Allow",
      "Action": [
        "rds:RebootDBInstance"
      ],
      "Resource": "*"
    },
    {
      "Sid": "ViewParameterGroups",
      "Effect": "Allow",
      "Action": [
        "rds:DescribeDBClusterParameterGroups",
        "rds:DescribeDBClusterParameters"
      ],
      "Resource": "*"
    },
    {
      "Sid": "ChangeParameterGroup",
      "Effect": "Allow",
      "Action": [
        "rds:ModifyDBCluster"
      ],
      "Resource": "*"
    },
    {
      "Sid": "EstimateMonthlyCosts",
      "Effect": "Allow",
      "Action": [
        "pricing:GetProducts",
        "docdb-elastic:ListClusterSnapshots"
      ],
      "Resource": "*"
    }
  ]
}
```

| Action | Used for |
|---|---|
| `rds:DescribeDBClusters` | Listing clusters, cluster details, cost estimates, the live status check before start/stop and the background status checks during it, and the live parameter group lookup on `p` |
| `rds:DescribeDBInstances` | Instances on the detail screen and in cost estimates, the live status check before a reboot, and instance statuses while a start/stop is in progress |
| `docdb-elastic:ListClusters` | Listing elastic clusters |
| `docdb-elastic:GetCluster` | Elastic instance counts and storage on the cluster list, elastic cluster and shard details, cost estimates, the live status check before start/stop, and the background status checks during it |
| `cloudwatch:GetMetricData` | Storage used, instance and shard metrics, and 30-day usage for cost estimates |
| `rds:DescribeEvents` | Cluster and instance events (`v`) |
| `rds:StartDBCluster`, `rds:StopDBCluster` | Starting and stopping instance-based clusters |
| `docdb-elastic:StartCluster`, `docdb-elastic:StopCluster` | Starting and stopping elastic clusters |
| `rds:RebootDBInstance` | Rebooting instances (`e` on the detail screen) |
| `rds:DescribeDBClusterParameterGroups` | Listing the parameter groups to compare with |
| `rds:DescribeDBClusterParameters` | Parameter values in the parameter group popup |
| `rds:ModifyDBCluster` | Switching a cluster to another parameter group (`a` in the popup) |
| `pricing:GetProducts` | Current list prices for cost estimates |
| `docdb-elastic:ListClusterSnapshots` | Counting elastic manual snapshots for backup cost estimates |

Notes:

- **Read-only use:** omit the `StartStopClusters`, `RebootInstances`, and `ChangeParameterGroup`
  statements. Everything else works, including viewing and comparing parameter groups; `s`/`S`
  will report that the start or stop wasn't permitted, `e` that the reboot wasn't, and `a` in the
  parameter group popup that the switch wasn't.
- **Limiting start/stop to specific clusters:** replace `"Resource": "*"` in the
  `StartStopClusters` statement with cluster ARNs —
  `arn:aws:rds:REGION:ACCOUNT_ID:cluster:CLUSTER_NAME` for instance-based clusters and
  `arn:aws:docdb-elastic:REGION:ACCOUNT_ID:cluster/CLUSTER_ID` for elastic clusters. Keep the
  other statements at `"*"`: they list and read everything in the region, and
  `docdb-elastic:ListClusters`, `docdb-elastic:ListClusterSnapshots`, `rds:DescribeEvents`, and
  `pricing:GetProducts` don't support resource-level permissions at all.
- **Limiting reboots to specific instances:** replace `"Resource": "*"` in the
  `RebootInstances` statement with instance ARNs,
  `arn:aws:rds:REGION:ACCOUNT_ID:db:INSTANCE_NAME`.
- **Limiting parameter group switches:** `rds:ModifyDBCluster` is authorized against both the
  cluster (`arn:aws:rds:REGION:ACCOUNT_ID:cluster:CLUSTER_NAME`) and the parameter group being
  switched to (`arn:aws:rds:REGION:ACCOUNT_ID:cluster-pg:GROUP_NAME`), so a scoped
  `ChangeParameterGroup` statement must list both.
- **The Price List API is always called in `us-east-1`**, whichever region you're viewing (it
  serves prices for every region). If a service control policy restricts which regions you can
  call, allow `pricing:GetProducts` in `us-east-1`.

### With fewer permissions

The tool keeps running when an action is denied and shows AWS's error message. What you lose:

| Missing action | Effect |
|---|---|
| `rds:DescribeDBClusters` | Instance-based clusters aren't listed (elastic clusters still are), and cost estimates fail. |
| `rds:DescribeDBInstances` | The instance table on the detail screen is empty (so there's nothing to reboot), and cost estimates fail. |
| `docdb-elastic:ListClusters` | Elastic clusters aren't listed. Everything else works, including cost estimates for instance-based clusters. |
| `docdb-elastic:GetCluster` | Elastic clusters are listed without instance or storage numbers, their detail screen shows an error, start/stop can't check their status, and their estimated cost shows `—`. |
| `cloudwatch:GetMetricData` | Storage and all metrics show `—` (cluster details and instance and shard lists still load), and cost estimates fail. |
| `rds:DescribeEvents` | The events popup shows AWS's error instead of events. |
| A start/stop action | `s`/`S` asks as usual, then reports that the start or stop wasn't permitted. |
| `rds:RebootDBInstance` | `e` asks as usual, then reports that the reboot wasn't permitted. |
| `rds:DescribeDBClusterParameters` | The parameter group popup shows an error instead of the current group's parameters. |
| `rds:DescribeDBClusterParameterGroups` | The popup shows the current group's parameters, but there's nothing to compare with or switch to. |
| `rds:ModifyDBCluster` | `a` asks as usual, then reports that the switch wasn't permitted. |
| `pricing:GetProducts` | `p` on the cluster list reports that costs can't be estimated. |
| `docdb-elastic:ListClusterSnapshots` | Elastic clusters' Backup cost shows `—` (and their Total a `*`). Instance-based estimates are unaffected. |

## Terminal tips

- **Colors:** many terminals support 24-bit color but don't advertise it. If colors look off, try
  `export COLORTERM=truecolor` before starting. The tool's colors are chosen to stay distinct in
  16- and 256-color terminals too.
- **Width:** the cluster list needs about 125 columns, and about 170 once the cost columns are
  added (more with long cluster names). In a narrower terminal, scroll the table sideways with
  `←` `→`.

## Not yet supported

Planned, following the DocumentDB console: creating, modifying, and deleting clusters and
instances; snapshots; creating, editing, and deleting parameter groups (viewing, comparing, and
switching a cluster's group are supported); subnet groups; event subscriptions; security group and encryption
management; and logs. See the [open issues](https://github.com/tmcallaghan/aws-documentdb-tui/issues)
for smaller improvements in progress.

## Development

```bash
pip install -e .
pip install pytest
python -m pytest tests/
```

AWS calls live in `src/aws/`, the cost calculation in `src/cost.py`, and the Textual screens in
`src/ui/`. The tests mock or stub every AWS call, so they run without credentials.

## License

Apache 2.0 — see [LICENSE](LICENSE).
