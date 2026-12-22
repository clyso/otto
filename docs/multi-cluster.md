# Multi-Cluster Guide

Add a Ceph cluster to otto once, then run any otto command on it by name.

## Quick start

```bash
otto config add prod --conf /etc/ceph/prod.conf \
    --keyring /etc/ceph/prod.client.admin.keyring
otto use prod
otto checkup
otto ceph -s
```

## Commands

### Add a cluster

```bash
otto config add NAME --conf FILE --keyring FILE [--user USER] [--store-name]
```

- `--user`: Ceph user for the keyring (default: `client.admin`)
- `--store-name`: also store `NAME` in the cluster, so everyone sees it (see
  [Shared name](#shared-name))

otto contacts the cluster and saves its fsid. The cluster must be reachable.
otto needs the `ceph` command on `PATH`; without it, every command on a
selected cluster fails (exit code 127).

What `config add` accepts:

- `NAME`: lowercase letters, digits, `.`, `_` and `-`, starting with a letter or
  digit, at most 63 characters.
- `--user`: `TYPE.ID`, where TYPE is `client`, `mon`, `osd`, `mds` or `mgr`.
  **otto assumes an admin user** (`client.admin` or one with the same caps).
  Another user is passed on to every tool through `CEPH_ARGS`, including the
  scripts that use librados (`upmap-remapped`, `clyso-rados-bulk`,
  `clyso-rgw-find-missing`): they connect with the conf and user otto selected,
  never a path or user of their own. Many commands and toolkit scripts need admin
  rights: with fewer caps they fail with "permission denied", and otto never
  falls back to `client.admin`. Support for users with limited rights may come
  later.
- `--conf`, `--keyring`: readable files. **A path that contains whitespace is
  refused** (Ceph splits `CEPH_ARGS` on whitespace): move the file, or use a
  symlink. `~` and relative paths are saved as absolute paths. otto saves the
  paths, not copies: if a file moves later, commands on that cluster fail.

### List, rename and delete

```bash
otto config ls
otto config rename OLD NEW [--store-name]
otto config delete NAME
```

`config delete` only removes the entry from otto's config. The cluster is not
changed. Deleting the cluster chosen with `otto use` clears that choice.

`config rename` keeps the cluster chosen with `otto use` chosen. With
`--store-name` it also renames the cluster for everyone (see
[Shared name](#shared-name)): the cluster must answer with the saved fsid,
otherwise nothing is changed.

### Choose a cluster

| Way | Applies to |
| --- | --- |
| `otto -C NAME <command>` | this one command |
| `export OTTO_CONNECT=NAME` | this terminal |
| `otto use NAME` | every terminal, until changed |

If more than one is set, `-C` wins, then `OTTO_CONNECT`, then `otto use`.
`-C` cannot be used with `config` or `use`, which only change otto's own config.

With none of them set, otto works as without multi-cluster support: no fsid
check, and Ceph tools use their defaults (`/etc/ceph/ceph.conf`). Only
`otto ceph` and `otto exec` refuse to run without a selected cluster.

When the cluster comes from `otto use`, every command prints
`otto: on cluster 'NAME'` on stderr, because it may have been changed in
another terminal.

`otto use NAME` checks the fsid first (see [Fsid check](#fsid-check)). A
different fsid, or a fsid that cannot be read: otto refuses, and nothing is
changed.

`OTTO_CONNECT` wins over `otto use`: with `OTTO_CONNECT=prod` exported,
`otto use lab` changes every other terminal, but this one stays on prod. otto
warns about it; `unset OTTO_CONNECT` to use lab here too.

### Run Ceph tools

```bash
otto ceph <args>            # for example: otto -C prod ceph osd tree
otto exec <command> <args>  # for example: otto -C prod exec rados lspools
```

Both run the tool as a normal process with `CEPH_ARGS` set to the cluster's
conf, keyring and user, and `CEPH_CONF` set to its conf. This happens for every
otto command on a selected cluster, and **replaces any `CEPH_ARGS` and
`CEPH_CONF` already set in your shell**, including extra options in them.

Put `-C` before the command: `otto -C prod ceph -s`. Before the command, only
otto's own options (`-C`/`--connect`, `-h`, `--version`) are accepted:
`otto --bogus ceph -s` is an error, never `ceph --bogus -s`.

otto exits with the tool's own exit code: 127 if the tool is not found, 126 if
it cannot be run, 128+N if a signal N ended it. Ctrl+C goes to the tool.

With a cluster selected, `toolkit clyso-ceph-diagnostics-collect` refuses its
own `-c`/`--ceph-config-file`, and a `CEPH_CONFIG_FILE` set in your shell to
another conf: `ceph` would follow otto's cluster and `radosgw-admin` the other
conf, mixing two clusters in one bundle.

**Only tools that read `CEPH_ARGS` or `CEPH_CONF` are pointed at the cluster.**
`otto exec` runs any command, but a tool that ignores both (for example `ssh`,
`cephadm`, `kubectl`, or a script with its own config) talks to whatever it is
configured for, even though otto's fsid check passed.

**The tool, and everything it starts, inherits `CEPH_ARGS`, `CEPH_CONF` and
`OTTO_CONNECT=NAME`.** For example, `otto -C prod exec bash` opens a shell in
which every `ceph` and `otto` command runs on prod. Nothing in the prompt says
so, and plain `ceph` commands in that shell are not checked again.

## Fsid check

When a cluster is selected, otto runs `ceph fsid` before the command and
compares it with the fsid saved at `config add`. A different fsid: otto refuses
(exit code 2).

**If the fsid cannot be read, otto refuses to run the command** (exit code 2),
whatever the command does, reading or changing the cluster:

```text
error: could not check the fsid of 'NAME' (...); refusing to run: the conf may reach another cluster. Try again when the cluster answers
```

The fsid cannot be read when the cluster gives no answer within 10 to 15
seconds, the keyring is refused or revoked, the conf or keyring was moved, or
`ceph` fails in any other way. otto refuses then, because the conf may now reach
another cluster that is only slow: Ceph tools wait for a monitor much longer
than otto's check (librados up to 5 minutes), so a command started anyway could
run on that other cluster once it answers.

This also means that while the monitors do not answer, **no otto command runs
on that cluster, not even `checkup`**. There is no option to skip the check:
wait until the cluster answers. To look at a cluster whose monitors are
struggling, run `ceph` yourself without otto, or use a saved report
(`checkup -i`), which needs no cluster.

The script that `upmap-remapped` prints checks the fsid again when it runs, and
stops if it cannot read it or it is not the saved one.

These skip the check, because they do not talk to a cluster: commands that read
saved files (`checkup -i`, `osd perf -f`, `pg distribution` with both
`--osd_tree_json` and `--pg_dump_json`), `toolkit` (the list) and
`toolkit echo`, `help`, `config ...` and `use` (which checks the fsid itself).

A toolkit script's help (`otto toolkit SCRIPT -h`) is not in that list: with a
cluster selected it checks the fsid too, so it is refused while the monitors do
not answer. To read a script's help then, use `otto toolkit echo SCRIPT`, which
shows the script itself and needs no cluster. With no cluster selected (no
`-C`, `OTTO_CONNECT` or `otto use`), `otto toolkit SCRIPT -h` works as before.

## Shared name

`--store-name` stores the name in the cluster (mon config-key
`otto/cluster_name`), so everyone who adds it sees the same name. It never
replaces a different stored name, except with `config rename --store-name`.
**Until someone stores it, the name is only local to your config.**

## `upmap-remapped` scripts

With a cluster selected, the script starts with lines that set `CEPH_ARGS`
(**overriding the shell's own**) and stop if run against a different cluster.
Keep them when you save or pass the script on.

These lines contain the absolute conf and keyring paths saved at `config add`.
Run the script on a host where the same files exist at the same paths:
anywhere else, `ceph fsid` fails and the script stops before changing anything.

## Config file and limits

Clusters are saved in `~/.config/otto/clusters.ini` (or `OTTO_CONFIG`),
readable only by you (mode 600). otto writes it to a temporary file and swaps it
in, so it is never half-written; a file that cannot be read stops otto, and is
never replaced. There is no file locking yet: two commands changing it at once
can lose one change.

The file can be edited by hand. Each entry is checked when it is used, with the
rules of `config add`: a broken entry is refused with a message, blocks only
itself, and shows as `BROKEN` in `config ls`. Fix it, or `otto config delete` it.
