# Copyright (C) 2025 Clyso
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Multi-cluster support for otto: add a Ceph cluster once, then use it by name.

Each cluster is a section in one INI file (~/.config/otto/clusters.ini, or
OTTO_CONFIG): its ceph.conf, keyring, Ceph user, and the fsid read when it was
added. Selecting a cluster (-C NAME, OTTO_CONNECT, or `otto use`) checks that
fsid live and then sets CEPH_ARGS, so every Ceph tool otto starts talks to it.
"""

import argparse
import configparser
import errno
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

DEFAULT_CONFIG = "~/.config/otto/clusters.ini"
NAME_KEY = "otto/cluster_name"  # the cluster's shared name, in the mon KV store
NAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,62}")  # always used with fullmatch()
FSID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
USER_RE = re.compile(r"(client|mon|osd|mds|mgr)\.[A-Za-z0-9._-]+")
TIMEOUT_S = 10  # per ceph call; a cluster that does not answer is only warned about

_ACTIVE: dict = {}  # the cluster this process checked and pointed Ceph at


def _fail(msg: str, code: int = 1):
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(code)


# ---- the config file ----


def config_path() -> Path:
    return Path(os.path.expanduser(os.environ.get("OTTO_CONFIG") or DEFAULT_CONFIG))


def load() -> configparser.ConfigParser:
    """The config file. A missing file is empty; one that exists but cannot be
    read stops otto, so a later save never replaces it with less. Entries are
    checked when used (_get), so one broken entry never blocks the others."""
    path = config_path()
    cp = configparser.ConfigParser(interpolation=None)
    if path.exists():
        try:
            with open(path, encoding="utf-8") as f:
                cp.read_file(f)
        except OSError as e:
            _fail(f"cannot read {path}: {e.strerror or e}")
        except configparser.Error as e:
            _fail(f"{path} is not a valid config file: {e}")
    return cp


def _problem(name: str, entry) -> str | None:
    """What is wrong with a saved cluster: its values reach shell scripts and
    CEPH_ARGS (split on whitespace), so each must have its expected shape."""
    if not NAME_RE.fullmatch(name):
        return "has an invalid name"
    for key in ("conf", "keyring", "user", "fsid"):
        if not entry.get(key):
            return f"is missing '{key}'"
    if any(c.isspace() for key in ("conf", "keyring") for c in entry[key]):
        return "has a path with whitespace"
    if not USER_RE.fullmatch(entry["user"]):
        return f"has an invalid user {entry['user']!r}"
    if not FSID_RE.fullmatch(entry["fsid"]):
        return f"has an invalid fsid {entry['fsid']!r}"
    if entry.get("name") and not NAME_RE.fullmatch(entry["name"]):
        return f"has an invalid shared name {entry['name']!r}"
    return None


def save(cp: configparser.ConfigParser, done: str = "") -> None:
    """Write the whole file to a temp file, then swap it in: never half-written.
    DONE says what already changed in the cluster, if saving fails after that."""
    path = config_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")  # 600
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                cp.write(f)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
    except OSError as e:
        _fail(
            f"{done + ', but ' if done else ''}cannot write {path}: {e.strerror or e}"
        )


def _section(name: str) -> str:
    return f"cluster {name}"


def clusters(cp: configparser.ConfigParser) -> dict[str, configparser.SectionProxy]:
    return {
        s.split(" ", 1)[1]: cp[s] for s in cp.sections() if s.startswith("cluster ")
    }


def _exists(cp: configparser.ConfigParser, name: str) -> None:
    if _section(name) not in cp:
        _fail(f"no cluster called '{name}' (see: otto config ls)")


def _get(cp: configparser.ConfigParser, name: str) -> configparser.SectionProxy:
    """A saved cluster, checked before it is used."""
    _exists(cp, name)
    problem = _problem(name, cp[_section(name)])
    if problem:
        _fail(
            f"{config_path()}: [cluster {name}] {problem}; fix it there, "
            f"or: otto config delete {name}"
        )
    return cp[_section(name)]


def _current(cp: configparser.ConfigParser) -> str | None:
    return cp.get("otto", "current", fallback=None) or None


# ---- talking to Ceph ----


def _run_ceph(entry, *args: str) -> subprocess.CompletedProcess:
    cmd = ["ceph", "--conf", entry["conf"], "--keyring", entry["keyring"]]
    cmd += ["--name", entry["user"], "--connect-timeout", str(TIMEOUT_S), *args]
    # ceph adds CEPH_ARGS after the arguments above, so an inherited one would win
    env = {k: v for k, v in os.environ.items() if k not in ("CEPH_ARGS", "CEPH_CONF")}
    try:
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_S + 5,
            check=False,
            env=env,
        )
    except FileNotFoundError:
        _fail("the ceph command is not on PATH", 127)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, errno.ETIMEDOUT, "", "timed out")


def _why(r: subprocess.CompletedProcess) -> str:
    lines = [line for line in r.stderr.splitlines() if line.strip()]
    return lines[-1] if lines else f"exit code {r.returncode}"


def live_fsid(entry) -> tuple[str | None, str]:
    """(the cluster's fsid, "") or (None, why it could not be read)."""
    r = _run_ceph(entry, "fsid")
    fsid = r.stdout.strip()
    if r.returncode == 0 and FSID_RE.fullmatch(fsid):
        return fsid, ""
    return None, _why(r)


def read_name(entry) -> tuple[str | None, str]:
    """(the cluster's shared name, ""), (None, "") when none is stored, or
    (None, why) when it could not be read: never mistake an error for "none"."""
    r = _run_ceph(entry, "config-key", "get", NAME_KEY)
    # exit code 2 alone is not enough: other ceph errors can exit with 2 too
    if r.returncode == errno.ENOENT and "Error ENOENT" in r.stderr:
        return None, ""
    name = r.stdout.strip()
    if r.returncode == 0 and NAME_RE.fullmatch(name):
        return name, ""
    if r.returncode == 0:
        return None, f"the stored value {name[:40]!r} is not a valid name"
    return None, _why(r)


def store_name(entry, name: str) -> None:
    r = _run_ceph(entry, "config-key", "set", NAME_KEY, name)
    if r.returncode != 0:
        _fail(f"could not store the name in the cluster: {_why(r)}")


def check_fsid(name: str, entry) -> str:
    """The cluster's fsid, once confirmed to be the saved one; otherwise refuse.
    A fsid that cannot be read is refused too, for every command: the conf may
    reach another cluster that is only slow."""
    live, why = live_fsid(entry)
    if live is None:
        _fail(
            f"could not check the fsid of '{name}' ({why}); refusing to run: the "
            "conf may reach another cluster. Try again when the cluster answers",
            2,
        )
    if live != entry["fsid"]:
        _fail(
            f"'{name}' was added with fsid {entry['fsid']}, but {entry['conf']} now "
            f"reaches {live}; refusing to run. If the cluster was rebuilt, add it "
            f"again: otto config delete {name}, then otto config add {name} ...",
            2,
        )
    return live


# ---- choosing the cluster for this command ----


def selected(flag: str | None, cp: configparser.ConfigParser):
    """(name, where it came from): -C, then OTTO_CONNECT, then `otto use`."""
    if flag:
        return flag, "-C"
    if os.environ.get("OTTO_CONNECT"):
        return os.environ["OTTO_CONNECT"], "OTTO_CONNECT"
    return _current(cp), "otto use"


def activate_selected_connection(flag: str | None) -> None:
    """Check the selected cluster's fsid, then point every Ceph tool at it."""
    _ACTIVE.clear()
    if not flag and not os.environ.get("OTTO_CONNECT") and not config_path().exists():
        return
    cp = load()
    name, source = selected(flag, cp)
    if not name:
        return
    entry = _get(cp, name)
    live = check_fsid(name, entry)
    if source == "otto use":  # it may have been set in another terminal
        print(f"otto: on cluster '{name}' (set with otto use)", file=sys.stderr)
    os.environ["CEPH_ARGS"] = (
        f"--conf {entry['conf']} --keyring {entry['keyring']} --name {entry['user']}"
    )
    os.environ["CEPH_CONF"] = entry["conf"]  # for librados tools, which skip --conf
    os.environ["OTTO_CONNECT"] = name  # an otto started from here keeps this cluster
    _ACTIVE.update(name=name, fsid=live, ceph_args=os.environ["CEPH_ARGS"])


def script_target_lines() -> list[str]:
    """Lines that make a printed script (otto -C X upmap-remapped | sh) run on the
    checked cluster, and check its fsid again when it runs. They override the
    caller's CEPH_ARGS. Empty when no cluster was selected."""
    if not _ACTIVE:
        return []
    fsid = _ACTIVE["fsid"]
    return [
        f"# made by otto for cluster {_ACTIVE['name']} (fsid {fsid})",
        f"export CEPH_ARGS={shlex.quote(_ACTIVE['ceph_args'])}",
        "live=$(ceph fsid) || exit 1",
        f'[ "$live" = {fsid} ] || {{ echo "otto: not cluster {fsid}" >&2; exit 1; }}',
    ]


# ---- otto config add / ls / delete / rename, and otto use ----


def _check_name(name: str) -> None:
    if not NAME_RE.fullmatch(name):
        _fail(
            f"invalid name {name!r}: use lowercase letters, digits, '.', '_' or '-', "
            "at most 63 characters"
        )


def _file(kind: str, raw: str) -> str:
    path = os.path.abspath(os.path.expanduser(raw))
    if any(c.isspace() for c in path):  # Ceph splits CEPH_ARGS on whitespace
        _fail(f"{kind} path {path!r} contains whitespace; move or symlink it")
    if not os.path.isfile(path) or not os.access(path, os.R_OK):
        _fail(f"{kind} {path} is not a readable file")
    return path


def cmd_add(args) -> None:
    _check_name(args.name)
    cp = load()
    if _section(args.name) in cp:
        _fail(f"'{args.name}' is already added (see: otto config ls)")
    if not USER_RE.fullmatch(args.user):
        _fail(f"invalid user {args.user!r}: expected TYPE.ID such as client.admin")
    entry = {
        "conf": _file("conf", args.conf),
        "keyring": _file("keyring", args.keyring),
        "user": args.user,
    }
    fsid, why = live_fsid(entry)
    if fsid is None:
        _fail(f"could not reach the cluster as {args.user}: {why}")
    shared, why = read_name(entry)
    if why:
        if args.store_name:  # it may hold a name we could not see: never overwrite
            _fail(
                f"could not read the cluster's shared name ({why}); nothing was changed"
            )
        print(
            f"warning: could not read the cluster's shared name ({why})",
            file=sys.stderr,
        )
    if args.store_name and shared != args.name:
        if shared:
            _fail(f"the cluster already calls itself '{shared}'; nothing was changed")
        store_name(entry, args.name)
        shared = args.name
    cp[_section(args.name)] = {**entry, "fsid": fsid, "name": shared or ""}
    save(cp)
    print(f"added '{args.name}' (fsid {fsid})")
    if shared:
        print(f"the cluster's shared name is '{shared}'")
    else:
        print("the cluster has no shared name yet; --store-name would store this one")


def cmd_ls(args) -> None:
    cp = load()
    rows = [["CURRENT", "NAME", "SHARED NAME", "USER", "FSID"]]
    broken = []
    for name, e in sorted(clusters(cp).items()):
        current = "*" if name == _current(cp) else ""
        problem = _problem(name, e)
        if problem:
            broken.append(f"'{name}' {problem}: fix it, or: otto config delete {name}")
        fsid = "BROKEN" if problem else e["fsid"]
        user = e.get("user") or "-"
        rows.append([current, name, e.get("name") or "-", user, fsid])
    if len(rows) == 1:
        print("no clusters added (see: otto config add --help)")
        return
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    for r in rows:
        print("  ".join(c.ljust(w) for c, w in zip(r, widths, strict=True)).rstrip())
    for line in broken:
        print(f"warning: {line}", file=sys.stderr)


def cmd_delete(args) -> None:
    cp = load()
    _exists(cp, args.name)  # a broken entry can still be deleted
    cp.remove_section(_section(args.name))
    if _current(cp) == args.name:
        cp.remove_option("otto", "current")  # choose again with otto use
    save(cp)
    print(f"deleted '{args.name}' from otto's config (the cluster is not changed)")


def cmd_rename(args) -> None:
    _check_name(args.new)
    cp = load()
    entry = dict(_get(cp, args.old))
    if _section(args.new) in cp:
        _fail(f"'{args.new}' is already added")
    done = ""
    if args.store_name:  # the cluster's shared name too, for everyone
        check_fsid(args.old, entry)  # only on the cluster it really is
        store_name(entry, args.new)
        entry["name"] = args.new
        done = f"the cluster is now called '{args.new}' for everyone"
    cp.remove_section(_section(args.old))
    cp[_section(args.new)] = entry
    if _current(cp) == args.old:
        cp["otto"]["current"] = args.new
    save(cp, done)
    print(f"renamed '{args.old}' to '{args.new}'")


def cmd_use(args) -> None:
    cp = load()
    check_fsid(args.name, _get(cp, args.name))
    if "otto" not in cp:
        cp["otto"] = {}
    cp["otto"]["current"] = args.name
    save(cp)
    print(f"now using '{args.name}' in every terminal")
    print(f"for this terminal only, instead: export OTTO_CONNECT={args.name}")
    env = os.environ.get("OTTO_CONNECT")
    if env and env != args.name:  # it wins over otto use, so this one stays there
        print(
            f"warning: OTTO_CONNECT={env} still applies in this terminal; "
            f"to use '{args.name}' here too: unset OTTO_CONNECT",
            file=sys.stderr,
        )


# ---- otto ceph ... / otto exec ... ----


_OTTO_OPTIONS = ("--connect", "--help", "--version")  # those before the command


def _unknown_before_command(argv: list[str]) -> list[str]:
    """Options before the command that otto does not know: `otto --bogus ceph`
    must not run `ceph --bogus`. -C, --connect (or an abbreviation such as
    --conn) and its value, -h and --version are otto's own."""
    unknown, i = [], 0
    while i < len(argv) and argv[i].startswith("-") and argv[i] != "--":
        arg = argv[i]
        name = arg.split("=", 1)[0]
        known = [o for o in _OTTO_OPTIONS if len(name) > 2 and o.startswith(name)]
        if arg == "-C" or (known == ["--connect"] and "=" not in arg):
            i += 2  # the value is the next word, even if it looks like a command
            continue
        if not (arg.startswith("-C") or arg == "-h" or known):
            unknown.append(arg)
        i += 1
    return unknown


def parse_args(parser: argparse.ArgumentParser, argv: list[str]) -> argparse.Namespace:
    """Parse otto's command line. After `ceph` / `exec`, arguments otto does not
    know (`otto ceph -s`) are passed on to the tool, in the order typed."""
    args, unknown = parser.parse_known_args(argv)
    tool = getattr(args, "passthrough", None)  # "ceph" or "exec"
    before = _unknown_before_command(argv)
    if tool and before:
        parser.error(f"unrecognized arguments: {' '.join(before)}")
    if tool:
        rest = args.rest
        if not unknown and rest[:1] == ["--"]:  # otto ceph -- -s: drop only that --
            rest = rest[1:]
        args.rest = [*unknown, *rest]
        first = args.rest[0] if args.rest else ""
        if first == "--connect" or first.startswith(("-C", "--connect=")):
            _fail(f"put -C before the command: otto -C NAME {tool} ...")
    elif unknown:
        parser.error(f"unrecognized arguments: {' '.join(unknown)}")
    if args.connect and getattr(args, "no_cluster", False):
        _fail("-C does not apply here: config and use work on otto's own config")
    return args


def _run(argv: list[str]) -> None:
    if not _ACTIVE:
        _fail("no cluster selected: otto use NAME, or otto -C NAME ...")
    try:
        proc = subprocess.Popen(argv)
    except FileNotFoundError:
        _fail(f"{argv[0]}: command not found", 127)
    except OSError as e:
        _fail(f"{argv[0]}: {e.strerror}", 126)
    while True:
        try:
            rc = proc.wait()
            break
        except KeyboardInterrupt:  # Ctrl+C already reached the child: let it finish
            continue
    sys.exit(128 - rc if rc < 0 else rc)


def _cmd_ceph(args) -> None:
    _run(["ceph", *args.rest])


def _cmd_exec(args) -> None:
    if not args.rest:
        _fail("usage: otto [-C NAME] exec COMMAND [ARGS...]")
    _run(args.rest)


# ---- the command line ----


def add_command_config(subparsers) -> None:
    p = subparsers.add_parser("config", help="Add and manage Ceph clusters")
    # no_cluster: these never use a cluster, so -C would be silently ignored
    p.set_defaults(skip_connection=True, no_cluster=True, func=lambda a: p.print_help())
    sub = p.add_subparsers(dest="config_command", metavar="")

    add = sub.add_parser("add", help="Add a cluster (reads its fsid and shared name)")
    add.add_argument("name", help="what you will type: otto -C NAME ...")
    add.add_argument("--conf", required=True, help="the cluster's ceph.conf")
    add.add_argument("--keyring", required=True, help="keyring for --user")
    add.add_argument("--user", default="client.admin", help="default: client.admin")
    add.add_argument(
        "--store-name",
        action="store_true",
        help="also store NAME in the cluster (mon KV), so everyone sees it",
    )
    add.set_defaults(func=cmd_add)

    sub.add_parser("ls", help="List added clusters").set_defaults(func=cmd_ls)

    rm = sub.add_parser("delete", help="Remove a cluster from otto's config")
    rm.add_argument("name")
    rm.set_defaults(func=cmd_delete)

    rn = sub.add_parser(
        "rename", help="Rename a cluster here (and in it: --store-name)"
    )
    rn.add_argument("old")
    rn.add_argument("new")
    rn.add_argument(
        "--store-name", action="store_true", help="also rename it for everyone"
    )
    rn.set_defaults(func=cmd_rename)

    use = subparsers.add_parser("use", help="Use this cluster from now on")
    use.add_argument("name")
    use.set_defaults(func=cmd_use, skip_connection=True, no_cluster=True)


def add_command_passthrough(subparsers) -> None:
    # add_help=False: `otto ceph --help` is ceph's own help
    c = subparsers.add_parser(
        "ceph", help="Run ceph on the selected cluster", add_help=False
    )
    c.add_argument("rest", nargs=argparse.REMAINDER)
    c.set_defaults(func=_cmd_ceph, passthrough="ceph")
    e = subparsers.add_parser(
        "exec", help="Run any Ceph tool (rados, rbd, ...) on the selected cluster"
    )
    e.add_argument("rest", nargs=argparse.REMAINDER, metavar="COMMAND")
    e.set_defaults(func=_cmd_exec, passthrough="exec")
