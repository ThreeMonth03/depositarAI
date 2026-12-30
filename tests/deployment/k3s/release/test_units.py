"""A release installs the systemd units of the nightly refresh."""

import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, time, timedelta
from io import StringIO
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from depositarai.catalog import embedding
from depositarai.operations.deployment.refresh.record import (
    START,
    start_on,
)
from depositarai.operations.deployment.release import (
    commands,
    refresh_binding,
    units,
)
from depositarai.operations.deployment.release import run as release
from depositarai.operations.shared.paths import repository_root
from tests.support.private_files import private_text

from .stand_in_commands import (
    BASELINE,
    HOURLY,
    NEW_EMBEDDING,
    OLD_EMBEDDING,
    REVISION,
    SLOT,
)


class RefreshUnitReleaseTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.unit_dir = self.root / "systemd/user"
        self.config = self.root / "refresh config.json"
        self.settings = {
            "root": str(self.root),
            "seed": {"revision": REVISION, "bundle_path": "/bundle"},
            "kubeconfig": "/own",
            "ca": "/ca.pem",
        }
        self.config.write_text(json.dumps(self.settings))
        self.embedding = OLD_EMBEDDING
        self.compared = self.root / "compared-embedding-digest"
        self.compared.write_text(OLD_EMBEDDING)
        self.journal = self.root / "refresh.json"
        self.write_binding(REVISION)
        self.checkout = repository_root()
        self.rendered = units.render_units(
            self.checkout, Path(sys.executable), self.config, START
        )
        self.next_elapse = f"Tue 2026-12-22 {START} UTC"
        self.active = False
        self.steps = []
        self.reachable = True
        self.can_disable = True
        self.show_overrides = {}
        launcher = str(self.checkout / "scripts/depositarai.py")
        self.argv = {
            f"{command}.service": [
                *(sys.executable, "-I", "-B", launcher),
                action,
                str(self.config),
                *options,
            ]
            for command, action, *options in (
                (
                    "depositarai-k3s-refresh",
                    "k3s-refresh",
                    "--record-scheduled-result",
                ),
                ("depositarai-k3s-visibility", "withdrawals", "check"),
                ("depositarai-k3s-find-facts", "find-facts"),
            )
        }
        self.live_argv = dict(self.argv)

    def write_binding(self, revision):
        active = {"slot": SLOT, "revision": revision}
        private_text(self.journal, json.dumps({"active": active}))

    def run_units(self, mode="--refresh-units", *comparison, paths=None):
        out, err = StringIO(), StringIO()
        self.steps, replace_file = [], units._replace_file

        def write(path, data):
            if path.parent == self.unit_dir:
                self.steps.append("write")
            replace_file(path, data)

        if mode == "--check-refresh-units":
            paths = (str(self.root),)
        elif paths is None:
            paths = (sys.executable, str(self.config))
        with (
            patch.object(
                sys,
                "argv",
                [
                    "release",
                    mode,
                    *paths,
                    *map(str, comparison),
                ],
            ),
            patch.object(release.Path, "cwd", return_value=self.checkout),
            patch.dict(
                os.environ,
                {"XDG_CONFIG_HOME": str(self.root), "XDG_RUNTIME_DIR": ""},
            ),
            patch.object(units, "datetime") as clock,
            patch.object(
                release.source_identity,
                "require_clean_revision",
                return_value=REVISION,
            ),
            patch.object(units, "_run", side_effect=self.systemctl) as ctl,
            patch.object(units, "_replace_file", write),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            started = start_on(date(2026, 12, 21))
            clock.now.return_value = started + timedelta(minutes=30)
            code = release.main()
        return code, out.getvalue().splitlines(), err.getvalue(), ctl

    def way_back(self):
        *command, config = self.argv[units.FIND_FACTS]
        return [*command, "--restore", config]

    def unit_properties(self, name):
        hour, limit = {
            "refresh": (START, "1h 16min"),
            "visibility": ("*:05:00", "21min"),
            "find-facts": ("20:55:00", "2h 20min"),
        }[name.removeprefix("depositarai-k3s-").rpartition(".")[0]]
        command = " ".join(self.argv[name.replace(".timer", ".service")])
        return {
            "FragmentPath": str(self.unit_dir / name),
            "DropInPaths": "",
            "ActiveState": "inactive",
            "UnitFileState": "disabled",
            "ExecStart": (
                f"{{ path={sys.executable} ; argv[]={command} ; "
                "ignore_errors=no }"
            ),
            "WorkingDirectory": str(self.checkout),
            "TimeoutStartUSec": limit,
            "ExecStopPost": (
                f"{{ path={sys.executable} ; "
                f"argv[]={' '.join(self.way_back())} ; "
                "ignore_errors=no }"
            ),
            "TimeoutStopUSec": "5min",
            "TimersCalendar": (
                f"{{ OnCalendar=*-*-* {hour} UTC ; next_elapse=n/a }}"
            ),
            "NextElapseUSecRealtime": self.next_elapse if self.active else "",
            **self.show_overrides.get(name, {}),
        }

    def systemctl(self, tool, scope, action, args, *, timeout, env_extra=None):
        self.assertEqual(20, timeout)
        if tool == "kubectl":
            self.assertEqual(("--kubeconfig", "/own"), scope[:2])
            self.assertEqual(("deployment", "filtered-embedding"), args[:2])
            image = f"embedding@{self.embedding}"
            row = {"template": {"spec": {"containers": [{"image": image}]}}}
            return json.dumps({"spec": row}).encode()
        self.assertEqual(
            f"/run/user/{os.getuid()}", env_extra["XDG_RUNTIME_DIR"]
        )
        if tool == "busctl":
            unit = args[1].rpartition("/")[2]
            argv = self.live_argv[unit.replace("_2d", "-").replace("_2e", ".")]
            argv = self.way_back() if args[3] == "ExecStopPost" else argv
            return json.dumps(
                {"data": [[sys.executable, argv, False]]}
            ).encode()
        if tool == "systemd-analyze":
            human = {"140min": "2h 20min", "76min": "1h 16min"}
            human = human.get(args[0], args[0])
            return f"Original: {args[0]}\n   Human: {human}\n".encode()
        self.assertIn("--user", scope)
        self.steps += [(action, *args)] * (not action.startswith("show"))
        if action == "show-environment" and not self.reachable:
            raise commands.ReleaseError("systemctl show-environment failed")
        if action == "daemon-reload":
            for name, desired in self.rendered.items():
                self.assertEqual(desired, (self.unit_dir / name).read_bytes())
        if action == "disable" and not self.can_disable:
            raise commands.ReleaseError("systemctl disable failed")
        if "--now" in args:
            self.active = action == "enable"
        if action == "show":
            selector, name = args
            properties = self.unit_properties(name)
            return "".join(
                f"{field}={properties[field]}\n"
                for field in selector.removeprefix("--property=").split(",")
            ).encode()
        return b""

    def write_installed(self, service, timer):
        self.unit_dir.mkdir(parents=True)
        installed = {units.SERVICE: service, units.TIMER: timer}
        for name, content in {**self.rendered, **installed}.items():
            (self.unit_dir / name).write_bytes(content)

    def assert_receipt(self, out, status):
        self.assertEqual(f"refresh_units={status}", out[0])
        receipt = json.loads(out[1])["release_receipt"]
        self.assertEqual(
            {
                "refresh_source_revision": REVISION,
                "refresh_units": status,
                "refresh_next_elapse": self.next_elapse,
            },
            receipt,
        )

    def assert_systemctl(self, ctl, *, hourly=False):
        self.assertEqual(
            [
                "show-environment",
                *["show"] * len(units.SERVICES),
                *["disable"] * hourly,
                "daemon-reload",
                *["show"] * 2 * len(units.SERVICES),
                *["enable", "start"] * hourly,
                "enable",
                "show",
            ],
            [
                call.args[2]
                for call in ctl.call_args_list
                if call.args[0] == "systemctl"
            ],
        )
        self.assertTrue(self.active)

    def test_drift_installs_target_units_and_records_next_elapse(self):
        command = f'{sys.executable} /previous/refresh.py "{self.config}" -s'
        service = (
            "[Service]\nWorkingDirectory=/previous\n"
            f"ExecStart={command}\nTimeoutStartSec=35min\n"
        ).encode()
        timer = b"[Timer]\nOnCalendar=*-*-* 20:10:00 UTC\n"
        self.write_installed(service, timer)
        code, out, err, ctl = self.run_units("--check-refresh-units")
        self.assertEqual(0, code, err)
        self.assertEqual(
            {
                units.SERVICE: [
                    "TimeoutStartSec",
                    "WorkingDirectory",
                    "ExecStart",
                    "bytes",
                ],
                units.TIMER: ["OnCalendar", "bytes"],
            },
            json.loads(out[0])["refresh_unit_drift"],
        )
        self.assertEqual({"show"}, {c.args[2] for c in ctl.call_args_list})
        service_path = self.unit_dir / units.SERVICE
        with service_path.open("rb") as previous:
            code, out, err, ctl = self.run_units()
            self.assertEqual(service, previous.read())
        self.assertEqual(0, code, err)
        installed = service_path.read_text()
        self.assertIn(f"WorkingDirectory={self.checkout}\n", installed)
        self.assertIn(f'"{sys.executable}" -I -B ', installed)
        self.assertIn(
            f'"{self.config}" --record-scheduled-result\n', installed
        )
        self.assert_systemctl(ctl)
        self.assert_receipt(out, "installed")

    def use_start(self, start, facts):
        """Let the settings name this start, and systemd know both times."""
        self.config.write_text(json.dumps({**self.settings, "start": start}))
        self.rendered = units.render_units(
            self.checkout,
            Path(sys.executable),
            self.config,
            time.fromisoformat(start),
        )
        self.show_overrides = {
            units._timer(name): {
                "UnitFileState": "enabled",
                "TimersCalendar": (
                    f"{{ OnCalendar=*-*-* {hour}:00 UTC ; next_elapse=n/a }}"
                ),
            }
            for name, hour in (
                (units.SERVICE, start),
                (units.FIND_FACTS, facts),
            )
        }
        self.next_elapse = f"Tue 2026-12-22 {start}:00 UTC"

    def test_another_start_moves_both_timers_while_they_are_off(self):
        self.write_installed(*list(self.rendered.values())[:2])
        self.use_start("07:30", "08:55")
        timers = (units.TIMER, units._timer(units.FIND_FACTS))
        pause, reload = ("disable", "--now", *timers), ("daemon-reload",)
        self.live_argv[units.SERVICE] = ["/previous"]
        self.assertEqual(1, self.run_units()[0])
        steps = [pause, "write", reload, ("enable", *timers)]
        self.assertEqual(steps, [step for step, _ in groupby(self.steps)])
        self.assertFalse(self.active)
        # The next run finds the new files, and starts the timers.
        self.live_argv = dict(self.argv)
        code, out, err, _ = self.run_units()
        self.assertEqual(0, code, err)
        self.assert_receipt(out, "unchanged")
        steps.remove("write")
        steps.append(("start", *timers))
        steps.append(("enable", "--no-reload", "--now", units.TIMER))
        self.assertEqual(steps, self.steps)
        self.next_elapse = "Tue 2026-12-22 19:30:00 UTC"
        code, _, err, _ = self.run_units()
        self.assertEqual((1, False), (code, self.active))
        self.assertIn("is not the next 07:30 UTC", err)
        # The next release finds nothing to change.
        self.show_overrides = {}
        code, out, err, _ = self.run_units("--check-refresh-units")
        self.assertEqual((0, ['{"refresh_unit_drift": {}}']), (code, out), err)

    def test_a_wrong_start_in_the_settings_file_is_named(self):
        self.write_installed(*list(self.rendered.values())[:2])
        self.config.write_text(json.dumps({**self.settings, "start": "07:15"}))
        for mode in ("--check-refresh-units", "--refresh-units"):
            code, out, err, _ = self.run_units(mode)
            self.assertEqual((1, []), (code, out))
            self.assertIn("(refresh.start: expected a time in UTC", err)

    def test_missing_refresh_settings_stop_both_unit_commands(self):
        self.write_installed(*list(self.rendered.values())[:2])
        self.config.unlink()
        for mode in ("--check-refresh-units", "--refresh-units"):
            with self.subTest(mode=mode):
                code, out, err, ctl = self.run_units(mode)
                self.assertEqual((1, []), (code, out))
                self.assertIn("refresh settings file is missing", err)
                self.assertIn("REFRESH_CONFIG", err)
                self.assertNotIn(str(self.config), err)
                ctl.assert_not_called()

    def test_release_requires_the_root_of_the_installed_refresh(self):
        self.write_installed(*list(self.rendered.values())[:2])
        other = self.root / "another"
        other.mkdir()
        self.config.write_text(
            json.dumps({**self.settings, "root": str(other)})
        )
        code, out, err, ctl = self.run_units("--check-refresh-units")
        self.assertEqual((1, []), (code, out))
        self.assertIn("refresh root", err)
        self.assertNotIn(str(other), err)
        ctl.assert_not_called()

    def test_the_units_need_absolute_paths_in_the_settings(self):
        self.write_installed(*list(self.rendered.values())[:2])
        seed = {**self.settings["seed"], "bundle_path": "~/bundle"}
        for setting, change in (
            ("ca", {"ca": "certificates/ca.pem"}),
            ("seed.bundle_path", {"seed": seed}),
        ):
            self.config.write_text(json.dumps({**self.settings, **change}))
            for mode in ("--check-refresh-units", "--refresh-units"):
                with self.subTest(setting=setting, mode=mode):
                    code, out, err, ctl = self.run_units(mode)
                    self.assertEqual((1, []), (code, out))
                    self.assertIn(f"need an absolute path: {setting})", err)
                    ctl.assert_not_called()

    def test_a_release_waits_until_the_refresh_is_stopped(self):
        self.write_installed(*list(self.rendered.values())[:2])
        for name, field, value in (
            (units.SERVICE, "ActiveState", "activating"),
            (units.TIMER, "ActiveState", "active"),
            (units.TIMER, "UnitFileState", "enabled-runtime"),
        ):
            with self.subTest(name=name, field=field):
                self.show_overrides = {name: {field: value}}
                code, out, err, _ = self.run_units("--check-refresh-units")
                self.assertEqual((1, []), (code, out))
                self.assertIn(f"disable --now {units.TIMER}", err)
        # This program changes the model on the cards. Its timer can stay on.
        for state in ("activating", "deactivating"):
            self.show_overrides = {units.FIND_FACTS: {"ActiveState": state}}
            code, out, err, _ = self.run_units("--check-refresh-units")
            self.assertEqual((1, []), (code, out))
            self.assertIn(f"run systemctl --user stop {units.FIND_FACTS}", err)
        # An answer in another format says nothing about the refresh.
        for value in ("inactive\nActiveState=failed", "inactive\nOther=1"):
            with self.subTest(value=value):
                self.show_overrides = {units.TIMER: {"ActiveState": value}}
                code, out, err, _ = self.run_units("--check-refresh-units")
                self.assertEqual((1, []), (code, out))
                self.assertIn("read-back mismatch", err)
        # A refresh that failed last night has ended too.
        self.show_overrides = {units.SERVICE: {"ActiveState": "failed"}}
        self.assertEqual(0, self.run_units("--check-refresh-units")[0])

    def test_the_image_check_uses_the_namespace_of_the_refresh(self):
        self.settings["environment"] = {
            "SITE_NAMESPACE": "library",
            "DEPOSITAR_SITE": "",
        }
        self.config.write_text(json.dumps(self.settings))
        code, _, err, ctl = self.run_units()
        self.assertEqual(0, code, err)
        [scope] = [
            call.args[1]
            for call in ctl.call_args_list
            if call.args[0] == "kubectl"
        ]
        self.assertEqual(
            scope, ("--kubeconfig", "/own", "--namespace", "library")
        )

    def comparison(self, **changes):
        """Write what evaluation.vectors writes after a pass."""
        report = {
            "old": self.recorded(OLD_EMBEDDING),
            "new": self.recorded(NEW_EMBEDDING),
            "max_difference": 0.00001,
            "text": "rain",
            "alone": True,
            "min_cosine": 0.99999999,
            **changes,
        }
        path = self.root / "comparison.json"
        path.write_text(json.dumps(report))
        return path

    @staticmethod
    def recorded(image, model=embedding.MODEL_DIGEST):
        return {
            "version": "0.40.25",
            "image_digest": image,
            "model_digest": model,
        }

    def test_a_new_embedding_image_needs_a_passed_comparison(self):
        self.embedding = NEW_EMBEDDING
        text = self.root / "names.txt"
        text.write_text(f"{OLD_EMBEDDING} {NEW_EMBEDDING}")
        self.assert_refused()
        self.assert_refused(self.root / "missing.json")
        self.assert_refused(text)
        other_image = self.recorded("sha256:" + "9" * 64)
        other_model = self.recorded(NEW_EMBEDDING, embedding.R07_MODEL_DIGEST)
        for changes in (
            {"max_difference": 0.0000101},
            {"max_difference": 2},
            {"max_difference": -1},
            {"max_difference": None},
            {"max_difference": False},
            {"new": other_image},
            {"new": self.recorded(OLD_EMBEDDING)},
            {"new": other_model},
            {
                "old": self.recorded(
                    OLD_EMBEDDING, embedding.R07_MODEL_DIGEST
                ),
                "new": other_model,
            },
            {"new": None},
        ):
            with self.subTest(changes=changes):
                self.assert_refused(self.comparison(**changes))
        result = self.comparison()
        whole = json.loads(result.read_bytes())
        for place, table in (("", whole), *whole.items()):
            for key in table if type(table) is dict else ():
                with self.subTest(place=place, missing=key):
                    part = json.loads(json.dumps(whole))
                    del (part[place] if place else part)[key]
                    result.write_text(json.dumps(part))
                    self.assert_refused(result)
        result.write_text(json.dumps(whole))
        self.assertEqual(0, self.run_units("--refresh-units", result)[0])
        self.assertEqual(NEW_EMBEDDING, self.compared.read_text())
        self.assertEqual(0, self.run_units()[0])
        # The way back needs a result too, and the service names the paths.
        self.embedding = OLD_EMBEDDING
        self.assertEqual(1, self.run_units(paths=())[0])
        run = self.run_units("--refresh-units", result, paths=())
        self.assertEqual(0, run[0])
        self.assertEqual(OLD_EMBEDDING, self.compared.read_text())

    def assert_refused(self, *paths):
        self.active = False
        code, out, err, _ = self.run_units("--refresh-units", *paths)
        self.assertEqual((1, [], False), (code, out, self.active))
        self.assertIn(f"{OLD_EMBEDDING} and {NEW_EMBEDDING}", err)
        self.assertEqual(OLD_EMBEDDING, self.compared.read_text())

    def test_the_comparison_must_be_about_the_model_of_the_refresh(self):
        manifest = {embedding.CATALOG_MANIFEST: embedding.R07_MODEL_DIGEST}
        self.settings["embedding"] = manifest
        self.config.write_text(json.dumps(self.settings))
        self.embedding = NEW_EMBEDDING
        self.assert_refused(self.comparison())
        result = self.comparison(
            old=self.recorded(OLD_EMBEDDING, embedding.R07_MODEL_DIGEST),
            new=self.recorded(NEW_EMBEDDING, embedding.R07_MODEL_DIGEST),
        )
        self.assertEqual(0, self.run_units("--refresh-units", result)[0])

    def test_the_timer_starts_only_after_the_new_image_is_recorded(self):
        self.embedding = NEW_EMBEDDING
        self.active = False
        paths = ("--refresh-units", self.comparison())
        replace = units._replace_file

        def full(path, data):
            if path == self.compared:
                raise OSError("disk full")
            replace(path, data)

        with patch.object(units, "_replace_file", full):
            self.assertEqual(1, self.run_units(*paths)[0])
            self.assertFalse(self.active)
            self.assertEqual(OLD_EMBEDDING, self.compared.read_text())
        self.assertEqual(0, self.run_units(*paths)[0])
        self.assertTrue(self.active)
        self.assertEqual(NEW_EMBEDDING, self.compared.read_text())
        # Without a new image, nothing has to be written.
        with patch.object(units, "_replace_file", full):
            self.assertEqual(0, self.run_units()[0])

    def test_an_unknown_old_embedding_image_keeps_the_timer_off(self):
        self.compared.unlink()
        result = self.root / "comparison.txt"
        result.write_text(OLD_EMBEDDING)
        code, _, err, _ = self.run_units("--refresh-units", result)
        self.assertIn("first record the embedding image", err)
        self.assertEqual((1, False), (code, self.active))

    def test_a_disabled_but_active_timer_can_still_refresh(self):
        with patch.object(units, "_run", side_effect=self.systemctl):
            self.assertFalse(units.is_on())
            for timer in map(units._timer, units.SERVICES):
                with self.subTest(timer=timer):
                    self.show_overrides = {timer: {"ActiveState": "active"}}
                    self.assertTrue(units.is_on())

    def test_matching_units_are_unchanged_and_timer_is_restored(self):
        self.write_installed(*list(self.rendered.values())[:2])
        # Without paths, the command uses those of the installed service.
        code, out, err, ctl = self.run_units(paths=())
        self.assertEqual(0, code, err)
        self.assert_systemctl(ctl)
        self.assert_receipt(out, "unchanged")

    def test_a_release_moves_the_visibility_unit_to_its_own_checkout(self):
        self.write_installed(*list(self.rendered.values())[:2])
        service = self.unit_dir / units.VISIBILITY
        service.write_bytes(
            service.read_bytes().replace(b"depositarai.py", b"visibility.py")
        )
        drift = json.loads(self.run_units("--check-refresh-units")[1][0])
        self.assertEqual(
            {units.VISIBILITY: ["ExecStart", "bytes"]},
            drift["refresh_unit_drift"],
        )
        # An enabled timer pauses during the change. Another one stays off.
        self.show_overrides = {HOURLY: {"UnitFileState": "enabled"}}
        code, out, err, ctl = self.run_units()
        self.assertEqual(0, code, err)
        self.assert_receipt(out, "installed")
        self.assert_systemctl(ctl, hourly=True)
        self.assertEqual(
            [("disable", "--now", HOURLY), ("enable", HOURLY)],
            [step for step in self.steps if step[-1] == HOURLY][:2],
        )
        self.assertEqual(self.rendered[units.VISIBILITY], service.read_bytes())

    def test_only_a_machine_like_ours_pins_the_units_to_its_cpus(self):
        for count, pinned in ((4, False), (None, False), (32, True)):
            with (
                self.subTest(count=count),
                patch.object(os, "cpu_count", return_value=count),
            ):
                units_ = units.render_units(
                    self.checkout, Path(sys.executable), self.config, START
                )
                for name in (units.SERVICE, units.VISIBILITY):
                    self.assertEqual(pinned, b"\nCPUAffinity=" in units_[name])
                    self.assertIn(b"\nNice=19\n", units_[name])

    def test_bootstrap_installs_missing_units_from_seed_binding(self):
        self.journal.unlink()
        with self.assertRaises(FileNotFoundError):
            refresh_binding.served_by_refresh(self.root)
        code, out, err, ctl = self.run_units()
        self.assertEqual(0, code, err)
        self.assert_systemctl(ctl)
        self.assert_receipt(out, "installed")
        names = {
            f"depositarai-k3s-{name}.{kind}"
            for name in ("refresh", "visibility", "find-facts")
            for kind in ("service", "timer")
        }
        self.assertEqual(names, {p.name for p in self.unit_dir.iterdir()})

    def test_incumbent_binding_cannot_install_target_units(self):
        self.write_binding(BASELINE["revision"])
        code, out, err, ctl = self.run_units()
        self.assertEqual(1, code)
        self.assertIn("refresh binding revision", err)
        self.assertEqual([], out)
        self.assertFalse(self.unit_dir.exists())
        ctl.assert_not_called()

    def test_wrong_next_elapse_refuses_receipt_and_disables_timer(self):
        for value in (
            "n/a",
            "Tue 2026-12-22 20:10:00 UTC",
            f"Wed 2026-12-23 {START} UTC",
        ):
            with self.subTest(value=value):
                self.next_elapse = value
                code, out, err, ctl = self.run_units()
                self.assertEqual(1, code)
                self.assertIn("NextElapseUSecRealtime", err)
                self.assertEqual([], out)
                self.assertEqual("disable", ctl.call_args.args[2])
                self.assertFalse(self.active)

    def test_live_unit_override_refuses_before_enabling(self):
        for name, field, value in (
            (
                units.SERVICE,
                "DropInPaths",
                "/example/refresh.service.d/override.conf",
            ),
            (
                units.TIMER,
                "DropInPaths",
                "/example/refresh.timer.d/override.conf",
            ),
            (units.TIMER, "FragmentPath", "/example/refresh.timer"),
            (units.SERVICE, "WorkingDirectory", "/previous"),
            (units.SERVICE, "TimeoutStartUSec", "35min"),
            (units.SERVICE, "ExecStart", "{ path=/wrong ; argv[]=/wrong }"),
            (units.VISIBILITY, "WorkingDirectory", "/previous"),
            (units.FIND_FACTS, "TimeoutStopUSec", "1min 30s"),
            (units.FIND_FACTS, "ExecStopPost", "{ path=/x ; argv[]=/x }"),
            (
                units.TIMER,
                "TimersCalendar",
                "{ OnCalendar=*-*-* 20:10:00 UTC ; next_elapse=n/a }",
            ),
        ):
            with self.subTest(field=field, name=name):
                self.show_overrides = {
                    HOURLY: {"UnitFileState": "enabled"},
                    name: {field: value},
                }
                code, out, err, ctl = self.run_units()
                self.assertEqual(1, code)
                self.assertIn(f"{name} {field}", err)
                self.assertEqual([], out)
                # Neither timer starts a unit that failed its check.
                self.assertIn(("disable", "--now", HOURLY), self.steps)
                self.assertEqual(("enable", HOURLY), self.steps[-1])

    def test_timer_mismatch_is_reported_even_when_disabling_fails(self):
        self.next_elapse = "n/a"
        self.can_disable = False
        code, out, err, _ = self.run_units()
        self.assertEqual(1, code)
        self.assertEqual([], out)
        self.assertIn("NextElapseUSecRealtime", err)
        self.assertIn("systemctl disable failed", err)

    def test_unreachable_manager_leaves_files_and_timer_untouched(self):
        self.write_installed(b"incumbent service", b"incumbent timer")
        self.active = True
        self.reachable = False
        code, out, err, ctl = self.run_units()
        self.assertEqual(1, code)
        self.assertIn("show-environment failed", err)
        self.assertEqual([], out)
        self.assertEqual(
            ["get", "show-environment"],
            [call.args[2] for call in ctl.call_args_list],
        )
        self.assertTrue(self.active)
        self.assertEqual(
            b"incumbent service", (self.unit_dir / units.SERVICE).read_bytes()
        )
        self.assertEqual(
            b"incumbent timer", (self.unit_dir / units.TIMER).read_bytes()
        )

    def test_live_arguments_must_preserve_config_path_as_one_argument(self):
        *command, config, option = self.argv[units.SERVICE]
        self.live_argv[units.SERVICE] = [*command, *config.split(), option]
        code, out, err, _ = self.run_units()
        self.assertEqual(1, code)
        self.assertFalse(self.active)
        self.assertEqual([], out)
        self.assertIn("ExecStart mismatch", err)
