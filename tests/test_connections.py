# Copyright (C) 2025 Clyso
# SPDX-License-Identifier: AGPL-3.0-or-later

import argparse
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import ClassVar
from unittest import mock

import clyso.ceph.ai.pg as pg
import clyso.ceph.otto as otto
import clyso.ceph.otto.connections as c

PINNED = "11111111-1111-1111-1111-111111111111"
OTHER = "22222222-2222-2222-2222-222222222222"


def _done(rc: int, out: str = "", err: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], rc, stdout=out, stderr=err)


class FakeCeph:
    """Stands in for _run_ceph: answers `fsid` and the mon KV store, records calls."""

    def __init__(self, fsid=PINNED, name=None):
        self.fsid, self.name, self.calls = fsid, name, []
        self.get_error = None  # e.g. 13: the name cannot be read

    def __call__(self, entry, *args):
        self.calls.append(args)
        if args == ("fsid",):
            return (
                _done(0, self.fsid + "\n") if self.fsid else _done(1, err="timed out")
            )
        if args[:2] == ("config-key", "get"):
            if self.get_error:
                return _done(self.get_error, err="Error EACCES: access denied")
            if self.name:
                return _done(0, self.name + "\n")
            return _done(2, err="Error ENOENT: ")  # real ceph, for a missing key
        if args[:2] == ("config-key", "set"):
            self.name = args[3]
            return _done(0)
        raise AssertionError(args)


class OttoTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        env = mock.patch.dict(
            os.environ, {"OTTO_CONFIG": str(self.dir / "clusters.ini")}, clear=False
        )
        env.start()
        self.addCleanup(env.stop)
        for var in ("OTTO_CONNECT", "CEPH_ARGS", "CEPH_CONF"):
            os.environ.pop(var, None)
        c._ACTIVE.clear()
        self.addCleanup(c._ACTIVE.clear)
        self.conf = self.dir / "prod.conf"
        self.conf.write_text("[global]\nmon host = 10.0.0.1\n")
        self.keyring = self.dir / "prod.keyring"
        self.keyring.write_text("[client.admin]\n\tkey = AQDsecret==\n")
        self.ceph = FakeCeph()
        patch = mock.patch.object(c, "_run_ceph", side_effect=self.ceph)
        patch.start()
        self.addCleanup(patch.stop)

    def run_cmd(self, func, **args):
        """Run a command; returns (stdout, stderr). A refusal raises SystemExit."""
        with (
            mock.patch("sys.stdout", new_callable=io.StringIO) as out,
            mock.patch("sys.stderr", new_callable=io.StringIO) as err,
        ):
            func(argparse.Namespace(**args))
        return out.getvalue(), err.getvalue()

    def add(self, name="prod", store_name=False, user="client.admin"):
        return self.run_cmd(
            c.cmd_add,
            name=name,
            conf=str(self.conf),
            keyring=str(self.keyring),
            user=user,
            store_name=store_name,
        )


class TestAdd(OttoTestCase):
    def test_add_saves_the_live_fsid(self):
        out, _ = self.add()
        self.assertIn(f"added 'prod' (fsid {PINNED})", out)
        entry = c.load()["cluster prod"]
        self.assertEqual(entry["fsid"], PINNED)
        self.assertEqual(entry["conf"], str(self.conf))
        self.assertEqual(os.stat(c.config_path()).st_mode & 0o777, 0o600)

    def test_add_reads_but_never_writes_the_shared_name(self):
        self.ceph.name = "berlin"
        out, _ = self.add()
        self.assertIn("shared name is 'berlin'", out)
        self.assertNotIn(("config-key", "set", c.NAME_KEY, "prod"), self.ceph.calls)

    def test_store_name_writes_it_only_when_asked_and_not_over_another(self):
        self.add(store_name=True)
        self.assertEqual(self.ceph.name, "prod")
        self.ceph.name = "berlin"
        with self.assertRaises(SystemExit):
            self.add(name="prod2", store_name=True)
        self.assertEqual(self.ceph.name, "berlin")  # never overwritten by add

    def test_an_unreachable_cluster_or_bad_input_is_not_added(self):
        self.ceph.fsid = None
        for bad in ({}, {"name": "Prod"}, {"name": "prod\n"}):
            with self.subTest(bad), self.assertRaises(SystemExit):
                self.add(**bad)
        self.assertFalse(c.config_path().exists())

    def test_the_user_must_be_a_ceph_user_with_no_spaces(self):
        for user in ("admin", "client.admin --conf /etc/ceph/other.conf"):
            with self.subTest(user), self.assertRaises(SystemExit):
                self.add(user=user)
        self.assertFalse(c.config_path().exists())

    def test_another_exit_code_2_is_not_read_as_no_name(self):
        self.ceph.name, self.ceph.get_error = "berlin", 2  # e.g. a usage error
        with self.assertRaises(SystemExit):
            self.add(store_name=True)
        self.assertEqual(self.ceph.name, "berlin")  # not overwritten
        self.assertFalse(c.config_path().exists())

    def test_a_name_that_cannot_be_read_is_never_overwritten(self):
        self.ceph.name, self.ceph.get_error = "berlin", 13  # set, but not readable
        with self.assertRaises(SystemExit):
            self.add(store_name=True)
        self.assertEqual(self.ceph.name, "berlin")
        self.assertFalse(c.config_path().exists())
        _, err = self.add()  # without --store-name: added, with a warning
        self.assertIn("could not read the cluster's shared name", err)


class TestCheckFsid(OttoTestCase):
    def setUp(self):
        super().setUp()
        self.add()

    def test_a_mismatch_refuses(self):
        self.ceph.fsid = OTHER  # the conf now points to another cluster
        with self.assertRaises(SystemExit) as cm:
            self.run_cmd(lambda _: c.activate_selected_connection("prod"))
        self.assertEqual(cm.exception.code, 2)
        self.assertNotIn("CEPH_ARGS", os.environ)
        self.assertFalse(c._ACTIVE)

    def test_a_match_points_ceph_at_the_cluster(self):
        os.environ["CEPH_ARGS"] = "--key AQDdummysecret=="
        _, err = self.run_cmd(lambda _: c.activate_selected_connection("prod"))
        self.assertEqual(
            os.environ["CEPH_ARGS"],
            f"--conf {self.conf} --keyring {self.keyring} --name client.admin",
        )
        self.assertEqual(c._ACTIVE["name"], "prod")
        self.assertNotIn("OTTO_CLUSTER", os.environ)  # removed: _ACTIVE is enough
        self.assertEqual(os.environ["CEPH_CONF"], str(self.conf))  # librados tools
        self.assertEqual(os.environ["OTTO_CONNECT"], "prod")  # an otto started later
        self.assertNotIn("AQDdummysecret", err)

    def test_an_unreachable_cluster_refuses_every_command(self):
        # the conf may reach another cluster that is only slow: nothing runs,
        # not even a command that only reads
        self.ceph.fsid = None
        with (
            mock.patch("sys.stderr", new_callable=io.StringIO) as err,
            self.assertRaises(SystemExit) as cm,
        ):
            c.activate_selected_connection("prod")
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("could not check the fsid of 'prod'", err.getvalue())
        self.assertIn("refusing to run", err.getvalue())
        self.assertNotIn("CEPH_ARGS", os.environ)
        self.assertFalse(c._ACTIVE)


class TestConfigFile(OttoTestCase):
    def test_an_unreadable_file_is_never_replaced(self):
        self.add()
        before = c.config_path().read_text()
        # fake the error: chmod 000 does not stop root, and CI runs as root
        denied = PermissionError(13, "Permission denied")
        with (
            mock.patch.object(c, "open", side_effect=denied, create=True),
            self.assertRaises(SystemExit),
        ):
            self.add(name="lab")
        self.assertEqual(c.config_path().read_text(), before)  # prod is still there

    def test_hand_edited_values_are_checked_when_read(self):
        good = {
            "conf": str(self.conf),
            "keyring": str(self.keyring),
            "user": "client.admin",
            "fsid": PINNED,
        }
        for bad in (
            {"fsid": ""},  # missing
            {"fsid": "x; rm -rf ~"},  # would reach a printed script
            {"conf": f"{self.conf} --keyring /other"},  # would split CEPH_ARGS
            {"user": "admin"},
            {"name": "Berlin"},
        ):
            entry = {k: v for k, v in {**good, **bad}.items() if v}
            text = "[cluster prod]\n" + "".join(
                f"{k} = {v}\n" for k, v in entry.items()
            )
            c.config_path().write_text(text)
            with self.subTest(bad), self.assertRaises(SystemExit):
                self.run_cmd(lambda _: c.activate_selected_connection("prod"))

    def test_a_broken_entry_blocks_only_itself(self):
        self.add()
        with c.config_path().open("a") as f:
            f.write("\n[cluster lab]\nconf = /my lab.conf\nkeyring = /k\n")
            f.write(f"user = client.admin\nfsid = {PINNED}\n")
        self.run_cmd(lambda _: c.activate_selected_connection("prod"))  # prod works
        with self.assertRaises(SystemExit):
            self.run_cmd(lambda _: c.activate_selected_connection("lab"))
        out, err = self.run_cmd(c.cmd_ls)
        self.assertIn("BROKEN", out)
        self.assertIn("'lab' has a path with whitespace", err)
        self.add(name="dev")  # adding still works, and keeps lab as it was
        self.run_cmd(c.cmd_delete, name="lab")  # the way to fix it
        self.assertEqual(sorted(c.clusters(c.load())), ["dev", "prod"])

    def test_a_failed_save_after_a_cluster_rename_says_so(self):
        self.add()
        with (
            mock.patch.object(
                c.os, "replace", side_effect=OSError(28, "No space left")
            ),
            self.assertRaises(SystemExit),
            mock.patch("sys.stderr", new_callable=io.StringIO) as err,
        ):
            c.cmd_rename(argparse.Namespace(old="prod", new="tokyo", store_name=True))
        self.assertIn("the cluster is now called 'tokyo' for everyone", err.getvalue())
        self.assertIn("cannot write", err.getvalue())

    def test_rename_for_everyone_needs_the_cluster_to_answer(self):
        self.add()
        self.ceph.fsid = None
        with self.assertRaises(SystemExit):
            self.run_cmd(c.cmd_rename, old="prod", new="tokyo", store_name=True)
        self.assertIsNone(self.ceph.name)
        self.assertIn("prod", c.clusters(c.load()))


class TestSelection(OttoTestCase):
    def setUp(self):
        super().setUp()
        self.add()
        self.add(name="lab")

    def activate(self, flag=None):
        _, err = self.run_cmd(lambda _: c.activate_selected_connection(flag))
        return c._ACTIVE.get("name"), err

    def test_flag_then_env_then_use(self):
        self.assertEqual(self.activate(), (None, ""))  # nothing chosen: no check
        self.run_cmd(c.cmd_use, name="lab")
        self.assertEqual(self.activate()[0], "lab")
        os.environ["OTTO_CONNECT"] = "prod"
        self.assertEqual(self.activate()[0], "prod")
        self.assertEqual(self.activate("lab")[0], "lab")

    def test_a_cluster_set_with_use_is_named_on_every_command(self):
        out, _ = self.run_cmd(c.cmd_use, name="lab")
        self.assertIn("export OTTO_CONNECT=lab", out)  # the per-terminal way
        self.assertIn("on cluster 'lab' (set with otto use)", self.activate()[1])
        self.assertNotIn("set with otto use", self.activate("prod")[1])

    def test_use_warns_when_otto_connect_still_wins_here(self):
        os.environ["OTTO_CONNECT"] = "prod"
        _, err = self.run_cmd(c.cmd_use, name="lab")
        self.assertIn("OTTO_CONNECT=prod still applies in this terminal", err)
        self.assertEqual(c._current(c.load()), "lab")  # saved for other terminals
        for env in ("lab", None):  # it already points there, or it is not set
            if env:
                os.environ["OTTO_CONNECT"] = env
            else:
                os.environ.pop("OTTO_CONNECT")
            with self.subTest(env=env):
                self.assertNotIn("OTTO_CONNECT", self.run_cmd(c.cmd_use, name="lab")[1])

    def test_use_checks_the_fsid_first(self):
        for fsid in (OTHER, None):  # another cluster, or no answer
            self.ceph.fsid = fsid
            with self.subTest(fsid=fsid), self.assertRaises(SystemExit):
                self.run_cmd(c.cmd_use, name="lab")
            self.assertIsNone(c._current(c.load()))

    def test_ls_delete_and_rename(self):
        self.run_cmd(c.cmd_use, name="lab")
        out, _ = self.run_cmd(c.cmd_ls)
        self.assertEqual([r.split()[0] for r in out.splitlines()[1:]], ["*", "prod"])
        self.run_cmd(c.cmd_rename, old="lab", new="lab2", store_name=False)
        self.assertEqual(c._current(c.load()), "lab2")  # stays selected
        self.assertIsNone(self.ceph.name)  # not changed in the cluster
        self.run_cmd(c.cmd_rename, old="lab2", new="lab3", store_name=True)
        self.assertEqual(self.ceph.name, "lab3")
        self.run_cmd(c.cmd_delete, name="lab3")
        self.assertEqual(sorted(c.clusters(c.load())), ["prod"])
        self.assertIsNone(c._current(c.load()))  # choose again with otto use


class TestPassthrough(OttoTestCase):
    def main(self, *argv):
        """Run otto's real command line; returns (what ceph/exec would run, err)."""
        ran = []
        with (
            mock.patch.object(otto, "activate_selected_connection"),
            mock.patch.object(c, "_run", side_effect=ran.append),
            mock.patch.object(c, "cmd_ls"),
            mock.patch.object(c, "cmd_use"),
            mock.patch.object(sys, "argv", ["otto", *argv]),
            mock.patch("sys.stdout", new_callable=io.StringIO),
            mock.patch("sys.stderr", new_callable=io.StringIO) as err,
        ):
            otto.main()
        return (ran[0] if ran else None), err.getvalue()

    def test_tool_arguments_are_passed_on_in_order(self):
        for argv, runs in (
            (("ceph", "-s"), ["ceph", "-s"]),
            (("-C", "a", "ceph", "-s"), ["ceph", "-s"]),
            (("ceph", "-f", "json", "status"), ["ceph", "-f", "json", "status"]),
            (
                ("ceph", "osd", "-f", "json", "tree"),
                ["ceph", "osd", "-f", "json", "tree"],
            ),
            (("ceph", "--help"), ["ceph", "--help"]),  # ceph's help, not otto's
            (("ceph", "--", "-s"), ["ceph", "-s"]),
            (("ceph", "-s", "--", "x"), ["ceph", "-s", "--", "x"]),  # a later -- stays
            (
                ("ceph", "--connect-timeout", "5", "health"),
                ["ceph", "--connect-timeout", "5", "health"],
            ),  # ceph's own option
            (("--connect=a", "exec", "rbd", "ls", "-p", "x"), ["rbd", "ls", "-p", "x"]),
            (("exec", "--", "rados", "-p", "x", "ls"), ["rados", "-p", "x", "ls"]),
            (("--conn", "a", "ceph", "-s"), ["ceph", "-s"]),  # an abbreviation
            (("-C", "ceph", "ceph", "-s"), ["ceph", "-s"]),  # a cluster called ceph
        ):
            with self.subTest(argv):
                self.assertEqual(self.main(*argv)[0], runs)

    def test_misplaced_or_ignored_c_is_refused(self):
        for argv in (
            ("ceph", "-C", "b", "fsid"),  # -C after the command
            ("ceph", "-Cb", "fsid"),
            ("exec", "--connect=b", "rados", "lspools"),
            ("-C", "a", "config", "ls"),  # config and use never use a cluster
            ("-C", "a", "use", "lab"),
            ("checkup", "-s"),  # unknown options are still errors elsewhere
            ("--bogus", "ceph", "-s"),  # never passed on: ceph --bogus -s
            ("-C", "a", "--bogus", "exec", "rados"),  # nor run as the command
        ):
            with self.subTest(argv), self.assertRaises(SystemExit) as cm:
                self.main(*argv)
            self.assertNotEqual(cm.exception.code, 0)

    def test_otto_connect_does_not_block_config(self):
        os.environ["OTTO_CONNECT"] = "a"  # e.g. inside otto -C a exec ...
        self.main("config", "ls")  # only -C itself is refused, not OTTO_CONNECT

    def test_exec_runs_only_on_a_selected_cluster(self):
        proc = mock.Mock()
        proc.wait.return_value = 3
        with mock.patch.object(c.subprocess, "Popen", return_value=proc) as popen:
            with self.assertRaises(SystemExit) as cm:
                self.run_cmd(c._cmd_exec, rest=["rados", "lspools"])
            popen.assert_not_called()
            self.assertEqual(cm.exception.code, 1)
            c._ACTIVE["name"] = "prod"
            with self.assertRaises(SystemExit) as cm:
                self.run_cmd(c._cmd_exec, rest=["rados", "lspools"])
            popen.assert_called_once_with(["rados", "lspools"])
            self.assertEqual(cm.exception.code, 3)  # the tool's own exit code

    def test_ctrl_c_lets_the_tool_finish_without_a_traceback(self):
        c._ACTIVE["name"] = "prod"
        proc = mock.Mock()
        proc.wait.side_effect = [KeyboardInterrupt, 130]  # Ctrl+C, then it exits
        with (
            mock.patch.object(c.subprocess, "Popen", return_value=proc),
            self.assertRaises(SystemExit) as cm,
        ):
            c._cmd_ceph(argparse.Namespace(rest=["-w"]))
        self.assertEqual(cm.exception.code, 130)  # the tool's status, no traceback
        proc.kill.assert_not_called()

    def test_a_printed_script_keeps_its_target(self):
        self.add()
        self.run_cmd(lambda _: c.activate_selected_connection("prod"))
        script = "\n".join([*c.script_target_lines(), 'echo "ran: $CEPH_ARGS"'])
        fake = self.dir / "ceph"  # answers `ceph fsid` like the cluster would
        fake.write_text('#!/bin/sh\necho "$LIVE"\n')
        fake.chmod(0o755)
        env = {**os.environ, "PATH": f"{self.dir}:{os.environ['PATH']}"}
        for live, ok in ((PINNED, True), (OTHER, False)):
            r = subprocess.run(  # noqa: S603
                ["sh", "-c", script],  # noqa: S607
                env={**env, "LIVE": live},
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual("ran: --conf" in r.stdout, ok, live)

    # Each librados tool, and arguments that take it straight to Rados(): with a
    # pool and a bucket given, clyso-rgw-find-missing never runs radosgw-admin
    LIBRADOS_TOOLS = (
        ("cern/upmap-remapped.py", ()),
        ("clyso-rados-bulk", ("stat", "obj", "-p", "data")),
        ("clyso-rgw-find-missing", ("data", "-b", "bkt")),
    )

    def run_librados_tool(
        self, tool: str, *argv: str, ceph_conf: str = "", ceph_args: str = ""
    ) -> tuple[str, subprocess.CompletedProcess]:
        """Run a toolkit script with a fake rados module: (rados calls, process)."""
        # the calls: the conffile and user given to Rados(), then conf_parse_env
        # and connect; empty when it never connected
        (self.dir / "rados.py").write_text(
            "import os\n"
            "class Rados:\n"
            "    def __init__(self, conffile, name=None):\n"
            "        self.calls = [f'conffile={conffile!r}', f'name={name}']\n"
            "    def conf_parse_env(self):\n"
            "        self.calls.append('conf_parse_env')\n"
            "    def connect(self):\n"
            "        self.calls.append('connect')\n"
            "        open(os.environ['LOG'], 'w').write(' '.join(self.calls))\n"
            "        os._exit(9)\n"
            "    __enter__ = connect\n"
            "    def __exit__(self, *exc):\n"
            "        pass\n"
        )
        log = self.dir / "log"
        log.unlink(missing_ok=True)
        env = {**os.environ, "PYTHONPATH": str(self.dir), "LOG": str(log)}
        for var, value in (("CEPH_CONF", ceph_conf), ("CEPH_ARGS", ceph_args)):
            if value:
                env[var] = value
            else:  # no cluster selected: otto sets neither
                env.pop(var, None)
        r = subprocess.run(  # noqa: S603
            [sys.executable, str(Path(c.__file__).parent / "tools" / tool), *argv],
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        return (log.read_text() if log.exists() else ""), r

    def rados_calls(self, tool: str, *argv: str, **env: str) -> str:
        return self.run_librados_tool(tool, *argv, **env)[0]

    def test_the_librados_tools_open_the_conf_otto_selected(self):
        # the conf otto -C checked (CEPH_CONF), never a path of the tool's own;
        # with no cluster selected, '' lets librados look for ceph.conf the way
        # ceph does. Then CEPH_ARGS (keyring and user) is read before connecting
        for tool, argv in self.LIBRADOS_TOOLS:
            for ceph_conf in ("/c/prod.conf", ""):
                with self.subTest(tool=tool, ceph_conf=ceph_conf):
                    self.assertEqual(
                        self.rados_calls(tool, *argv, ceph_conf=ceph_conf),
                        f"conffile={ceph_conf!r} name=None conf_parse_env connect",
                    )

    # librados fixes the user when Rados() is created, so conf_parse_env() cannot
    # set it: each tool must pass the user from CEPH_ARGS as Rados(name=...), the
    # one `ceph` would use: CEPH_ARGS split on whitespace (no shell quoting), the
    # last --name, else the last --id
    USERS = (
        ("--conf /c/p.conf --keyring /c/ro.keyring --name client.ro", "client.ro"),
        ("--name=client.ro", "client.ro"),
        ("-n client.ro", "client.ro"),
        ("--id ro", "client.ro"),
        ("--id=ro", "client.ro"),
        ("--user ro", "client.ro"),
        ("-i ro", "client.ro"),
        ("--keyring /c/admin.keyring", "None"),  # no user: librados' default
        ("", "None"),
        ("--keyring /c/o'neil.keyring --name client.ro", "client.ro"),  # a quote
        ('--keyring /c/"ro".keyring --id ro', "client.ro"),
        ("--name client.admin --name client.ro", "client.ro"),  # the last one
        ("--id admin --id ro", "client.ro"),
        ("--id admin --name client.ro", "client.ro"),  # --name over --id
        ("--name client.ro --id admin", "client.ro"),
        ("--name", "None"),  # no value
    )

    def test_the_librados_tools_connect_as_the_saved_user(self):
        for tool, argv in self.LIBRADOS_TOOLS:
            for ceph_args, name in self.USERS:
                with self.subTest(tool=tool, ceph_args=ceph_args):
                    calls = self.rados_calls(tool, *argv, ceph_args=ceph_args)
                    self.assertIn(f" name={name} conf_parse_env connect", calls)

    def test_upmap_help_never_connects(self):
        # printing help must never connect to a cluster, or change anything
        for flag in ("-h", "--help"):
            with self.subTest(flag):
                calls, r = self.run_librados_tool("cern/upmap-remapped.py", flag)
                self.assertEqual(calls, "")
                self.assertEqual(r.returncode, 0)
                self.assertIn("usage:", r.stdout)


def _gnu_getopt() -> bool:
    """Tell whether util-linux getopt, which the diagnostics script needs, is here."""
    try:  # macOS has BSD getopt
        return subprocess.run(["getopt", "-T"], check=False).returncode == 4  # noqa: S607
    except FileNotFoundError:
        return False


@unittest.skipUnless(_gnu_getopt(), "needs GNU getopt")
class TestDiagnosticsConf(unittest.TestCase):
    """With otto -C, the diagnostics script's own -c is refused."""

    # it would mix two clusters in one bundle: ceph follows CEPH_ARGS,
    # radosgw-admin follows -c

    TOOL = Path(c.__file__).parent / "tools" / "clyso-ceph-diagnostics-collect"

    def run_tool(self, *argv, **env):
        return subprocess.run(  # noqa: S603
            [str(self.TOOL), *argv],
            env={**os.environ, "CEPH": "false", "RADOSGW_ADMIN": "false", **env},
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )

    def test_c_is_refused_with_a_selected_cluster(self):
        selected = {"OTTO_CONNECT": "prod", "CEPH_ARGS": "--conf /c/prod.conf"}
        for argv in (
            ("-c", "/other.conf"),
            ("--ceph-config-file=/other.conf",),
            ("--ceph-c", "/other.conf"),  # an abbreviation
            ("-uc", "/other.conf"),  # with another short option
        ):
            with self.subTest(argv):
                r = self.run_tool(*argv, **selected)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("cannot be used with otto -C", r.stderr)

    def test_an_inherited_conf_is_refused_with_a_selected_cluster(self):
        # CEPH_CONFIG_FILE from the shell would reach radosgw-admin and the
        # bundle's ceph.conf just like -c; CEPH_CONF (otto's conf) is fine
        selected = {
            "OTTO_CONNECT": "prod",
            "CEPH_ARGS": "--conf /c/prod.conf",
            "CEPH_CONF": "/c/prod.conf",
        }
        r = self.run_tool(**selected, CEPH_CONFIG_FILE="/other.conf")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(
            "CEPH_CONFIG_FILE=/other.conf cannot be used with otto -C", r.stderr
        )
        # -t 0 stops it right after the check, before it runs anything
        for inherited in ("/c/prod.conf", None):
            env = {**selected}
            if inherited:
                env["CEPH_CONFIG_FILE"] = inherited
            with self.subTest(inherited=inherited):
                r = self.run_tool("-t", "0", **env)
                self.assertNotIn("cannot be used with otto -C", r.stderr)
                self.assertIn("Invalid ceph timeout", r.stdout + r.stderr)


class TestSkipConnection(unittest.TestCase):
    """Only commands that talk to a cluster check it first."""

    def checks_cluster(self, *argv):
        with contextlib.ExitStack() as stack:
            activate = stack.enter_context(
                mock.patch.object(otto, "activate_selected_connection")
            )
            for module, handler in (
                (otto, "subcommand_checkup"),
                (otto, "subcommand_osd_perf"),
                (otto, "toolkit_echo"),
                (otto, "toolkit_help"),
                (otto, "toolkit_run"),
                (pg, "pg_distribution"),
                (c, "_cmd_ceph"),
                (c, "cmd_ls"),
                (c, "cmd_use"),
            ):
                stack.enter_context(mock.patch.object(module, handler))
            stack.enter_context(mock.patch.object(sys, "argv", ["otto", *argv]))
            otto.main()
        return activate.called

    def test_offline_and_config_commands_skip_it(self):
        both = ("--osd_tree_json", "t.json", "--pg_dump_json", "p.json")
        for argv in (
            ("checkup", "-i", "report.json"),
            ("osd", "perf", "-f", "perf.json"),
            ("pg", "distribution", *both),
            ("toolkit",),
            ("toolkit", "echo", "x"),
            ("config", "ls"),
            ("use", "prod"),
        ):
            with self.subTest(argv):
                self.assertFalse(self.checks_cluster(*argv))

    def test_everything_else_checks_it(self):
        for argv in (
            ("checkup",),
            ("osd", "perf"),
            ("pg", "distribution", "--pg_dump_json", "p.json"),
            ("toolkit", "clyso-ceph-diagnostics-collect"),
            ("toolkit", "clyso-rados-bulk", "-h"),  # a tool's help too
            ("ceph", "-s"),
        ):
            with self.subTest(argv):
                self.assertTrue(self.checks_cluster(*argv))


class TestErrors(OttoTestCase):
    """Bad input or a failing cluster: a clear error, no traceback, no change."""

    def refused(self, func, **args):
        """Run a command that must fail; returns its error text."""
        with self.assertRaises(SystemExit) as cm:
            self.run_cmd(func, **args)
        self.assertNotEqual(cm.exception.code, 0)
        return self.err

    def run_cmd(self, func, **args):
        with (
            mock.patch("sys.stdout", new_callable=io.StringIO) as out,
            mock.patch("sys.stderr", new_callable=io.StringIO) as err,
        ):
            try:
                func(argparse.Namespace(**args))
            finally:
                self.err = err.getvalue()
        return out.getvalue(), self.err

    def test_add_refuses_bad_files_and_a_name_already_added(self):
        self.add()
        before = c.config_path().read_text()
        spaced = self.dir / "my prod.conf"
        spaced.write_text("[global]\n")
        for name, conf, why in (
            ("prod", self.conf, "already added"),
            ("lab", self.dir / "missing.conf", "not a readable file"),
            ("lab", spaced, "contains whitespace"),
        ):
            with self.subTest(why):
                err = self.refused(
                    c.cmd_add,
                    name=name,
                    conf=str(conf),
                    keyring=str(self.keyring),
                    user="client.admin",
                    store_name=False,
                )
                self.assertIn(why, err)
        self.assertEqual(c.config_path().read_text(), before)

    def test_a_failed_name_write_saves_nothing(self):
        def deny_set(entry, *args):
            if args[:2] == ("config-key", "set"):
                return _done(13, err="Error EACCES: access denied")
            return self.ceph(entry, *args)

        with mock.patch.object(c, "_run_ceph", side_effect=deny_set):
            err = self.refused(
                c.cmd_add,
                name="prod",
                conf=str(self.conf),
                keyring=str(self.keyring),
                user="client.admin",
                store_name=True,
            )
        self.assertIn("could not store the name", err)
        self.assertFalse(c.config_path().exists())

    def test_unknown_or_taken_names_are_refused(self):
        self.add()
        self.add(name="lab")
        self.assertIn(
            "no cluster called 'nope'", self.refused(c.cmd_delete, name="nope")
        )
        self.assertIn("no cluster called 'nope'", self.refused(c.cmd_use, name="nope"))
        for new, why in (("lab", "already added"), ("Bad", "invalid name")):
            with self.subTest(new):
                err = self.refused(c.cmd_rename, old="prod", new=new, store_name=False)
                self.assertIn(why, err)
        self.assertEqual(sorted(c.clusters(c.load())), ["lab", "prod"])

    def test_an_unknown_cluster_from_c_or_otto_connect_is_refused(self):
        self.add()
        for flag, env in (("nope", None), (None, "nope")):
            if env:
                os.environ["OTTO_CONNECT"] = env
            with self.subTest(flag=flag, env=env):
                err = self.refused(lambda _, f=flag: c.activate_selected_connection(f))
                self.assertIn("no cluster called 'nope'", err)

    def test_a_corrupt_config_file_is_a_clear_error(self):
        c.config_path().write_text("[cluster prod\nconf = /x\n")
        self.assertIn("is not a valid config file", self.refused(c.cmd_ls))

    def test_ls_with_nothing_added(self):
        out, _ = self.run_cmd(c.cmd_ls)
        self.assertIn("no clusters added", out)

    def test_exec_errors_and_exit_codes(self):
        c._ACTIVE["name"] = "prod"
        self.assertIn("usage:", self.refused(c._cmd_exec, rest=[]))
        with self.assertRaises(SystemExit) as cm:
            self.run_cmd(c._cmd_exec, rest=["no-such-tool-xyz"])
        self.assertEqual(cm.exception.code, 127)
        self.assertIn("command not found", self.err)
        with self.assertRaises(SystemExit) as cm:  # a tool ended by SIGTERM
            self.run_cmd(c._cmd_exec, rest=["sh", "-c", "kill -TERM $$"])
        self.assertEqual(cm.exception.code, 128 + 15)


class TestRunCeph(unittest.TestCase):
    """The real _run_ceph, with only subprocess faked."""

    ENTRY: ClassVar[dict] = {
        "conf": "/c/prod.conf",
        "keyring": "/c/prod.keyring",
        "user": "client.ro",
    }

    def test_the_command_it_runs(self):
        inherited = {"CEPH_ARGS": "--conf /other.conf", "CEPH_CONF": "/other.conf"}
        with (
            mock.patch.dict(os.environ, inherited),
            mock.patch.object(
                c.subprocess, "run", return_value=_done(0, PINNED)
            ) as run,
        ):
            self.assertEqual(c.live_fsid(self.ENTRY), (PINNED, ""))
        env = run.call_args.kwargs["env"]  # ceph would let these override --conf
        self.assertNotIn("CEPH_ARGS", env)
        self.assertNotIn("CEPH_CONF", env)
        cmd = run.call_args.args[0]
        self.assertEqual(
            cmd,
            [
                "ceph",
                "--conf",
                "/c/prod.conf",
                "--keyring",
                "/c/prod.keyring",
                "--name",
                "client.ro",
                "--connect-timeout",
                str(c.TIMEOUT_S),
                "fsid",
            ],
        )
        self.assertEqual(run.call_args.kwargs["timeout"], c.TIMEOUT_S + 5)

    def test_no_ceph_a_timeout_and_garbage(self):
        with (
            mock.patch.object(c.subprocess, "run", side_effect=FileNotFoundError),
            mock.patch("sys.stderr", new_callable=io.StringIO) as err,
            self.assertRaises(SystemExit) as cm,
        ):
            c.live_fsid(self.ENTRY)
        self.assertEqual(cm.exception.code, 127)
        self.assertIn("ceph command is not on PATH", err.getvalue())
        late = subprocess.TimeoutExpired("ceph", 15)
        with mock.patch.object(c.subprocess, "run", side_effect=late):
            self.assertEqual(c.live_fsid(self.ENTRY), (None, "timed out"))
        with mock.patch.object(c.subprocess, "run", return_value=_done(0, "hello")):
            self.assertEqual(c.live_fsid(self.ENTRY)[0], None)  # not an fsid

    def test_an_invalid_stored_name_is_reported_not_used(self):
        with mock.patch.object(c.subprocess, "run", return_value=_done(0, "Berlin!")):
            name, why = c.read_name(self.ENTRY)
        self.assertIsNone(name)
        self.assertIn("not a valid name", why)


class TestMainPassesTheTarget(unittest.TestCase):
    """otto -C NAME on the real command line reaches the cluster check."""

    def target(self, *argv):
        with (
            mock.patch.object(otto, "activate_selected_connection") as activate,
            mock.patch.object(c, "_cmd_ceph"),
            mock.patch.object(sys, "argv", ["otto", *argv]),
        ):
            otto.main()
        return activate.call_args.args[0]

    def test_c_and_connect_forms(self):
        self.assertEqual(self.target("-C", "prod", "ceph", "-s"), "prod")
        self.assertEqual(self.target("--connect=prod", "ceph", "-s"), "prod")
        self.assertEqual(self.target("-Cprod", "ceph", "-s"), "prod")
        self.assertIsNone(self.target("ceph", "-s"))  # then OTTO_CONNECT / otto use


if __name__ == "__main__":
    unittest.main()
