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

### List, rename and delete

```bash
otto config ls
otto config rename OLD NEW [--store-name]
otto config delete NAME
```

`config delete` only removes the entry from otto's config. The cluster is not
changed.

### Choose a cluster

| Way | Applies to |
| --- | --- |
| `otto -C NAME <command>` | this one command |
| `export OTTO_CONNECT=NAME` | this terminal |
| `otto use NAME` | every terminal, until changed |

If more than one is set, `-C` wins, then `OTTO_CONNECT`, then `otto use`.

When the cluster comes from `otto use`, every command prints
`otto: on cluster 'NAME'` on stderr, because it may have been changed in
another terminal.

### Run Ceph tools

```bash
otto ceph <args>            # for example: otto -C prod ceph osd tree
otto exec <command> <args>  # for example: otto -C prod exec rados lspools
```

Both run the tool as a normal process with `CEPH_ARGS` set to the cluster's
conf, keyring and user. Put `-C` before the command: `otto -C prod ceph -s`.

## Fsid check

Before each command, otto runs `ceph fsid` and compares it with the fsid saved
at `config add`. A different fsid: otto refuses (exit code 2). No answer within
about 15 seconds: otto warns and runs anyway. Commands that read saved files
(`checkup -i`, `osd perf -f`) skip the check.

## Shared name

`--store-name` stores the name in the cluster (mon config-key
`otto/cluster_name`), so everyone who adds it sees the same name. It never
replaces a different stored name, except with `config rename --store-name`.
**Until someone stores it, the name is only local to your config.**

## `upmap-remapped` scripts

With a cluster selected, the script starts with lines that set `CEPH_ARGS`
(**overriding the shell's own**) and stop if run against a different cluster.
Keep them when you save or pass the script on.

## Config file and limits

Clusters are saved in `~/.config/otto/clusters.ini` (or `OTTO_CONFIG`). There
is no file locking yet: two commands changing it at once can lose one change.
