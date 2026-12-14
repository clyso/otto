# Copyright (C) 2025 Clyso
# SPDX-License-Identifier: AGPL-3.0-or-later

import os
import sys
import subprocess
import argparse

from clyso.ceph.otto.connections import script_target_lines


def add_command_upmap_remapped(subparsers) -> None:
    """Add the upmap command to the cluster subparser."""
    parser_upmap = subparsers.add_parser(
        "upmap-remapped",
        help="PG upmap tools to quickly make remapped PGs active+clean",
        description=(
            "Upmap tools use Ceph's pg-upmap-items functionality to quickly modify "
            "all PGs which are currently remapped to become active+clean. "
            "This is useful after changing crush rules, tunables, or adding capacity."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Usage procedure:
    1. Backup your osdmaps, crush maps, ...
    2. Set the norebalance flag: 'ceph osd set norebalance'
    3. Make your change (tunables, add osds, etc...)
    4. Run this command to generate the script: 'otto upmap-remapped'
    5. Execute the script twice: 'otto upmap-remapped | sh -x'
    6. After cluster is 100% active+clean, unset norebalance: 'ceph osd unset norebalance'
    7. The ceph-mgr balancer in upmap mode will gradually remove the added upmap-items entries
""",
    )

    parser_upmap.add_argument(
        "--ignore-backfilling",
        action="store_true",
        help="Ignore PGs that are backfilling but not in backfill+wait state",
    )

    parser_upmap.set_defaults(func=upmap_remapped)


def upmap_remapped(args: argparse.Namespace) -> None:
    """Run the upmap-remapped tool."""
    tools_dir = get_tools_dir()

    if not tools_dir:
        print("Error: Ceph Tools directory not found", file=sys.stderr)
        exit(1)

    upmap_script = os.path.join(tools_dir, "cern/upmap-remapped.py")

    if not os.path.exists(upmap_script):
        print(f"Error: Upmap script not found at {upmap_script}", file=sys.stderr)
        exit(1)

    cmd = [upmap_script]

    if args.ignore_backfilling:
        cmd.append("--ignore-backfilling")

    # The script runs later in another shell (`| sh -x`) that never sees otto's
    # -C target: these lines carry it there and check the fsid again at run time.
    for line in script_target_lines():
        print(line)
    sys.stdout.flush()

    process = None
    try:
        process = subprocess.Popen(cmd)
        return_code = process.wait()
    except KeyboardInterrupt:
        if process:
            process.terminate()
            return_code = process.wait()
        else:
            print(
                "Process creation interrupted or failed before start.", file=sys.stderr
            )
            exit(1)

    if return_code != 0:
        print(f"Error: Upmap script failed with code {return_code}", file=sys.stderr)
        exit(return_code)


def get_tools_dir() -> str:
    """Get the directory containing the tools."""
    tools_dir_candidates = [
        os.path.abspath(os.path.join(os.path.dirname(__file__), "tools")),
        "/usr/libexec/otto/tools",
        "/usr/share/otto/tools",
        "/usr/lib/otto/tools",
    ]

    for tools_dir in tools_dir_candidates:
        if os.path.exists(tools_dir):
            return tools_dir

    return ""
