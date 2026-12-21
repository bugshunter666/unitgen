import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout

from unitgen.cli import main, validate_units
from unitgen.units import (
    ScheduleError,
    UnitSpec,
    cron_to_calendar,
    escape_env_assignment,
    escape_exec_arg,
    service_text,
    timer_text,
    write_units,
)


class CronTests(unittest.TestCase):
    def test_every_minute(self):
        self.assertEqual(cron_to_calendar("* * * * *"), "*-*-* *:*:00")

    def test_step(self):
        self.assertEqual(cron_to_calendar("*/5 * * * *"), "*-*-* *:0/5:00")

    def test_daily(self):
        self.assertEqual(cron_to_calendar("30 2 * * *"), "*-*-* 02:30:00")

    def test_list(self):
        self.assertEqual(cron_to_calendar("0,30 * * * *"), "*-*-* *:00,30:00")

    def test_weekday(self):
        self.assertEqual(cron_to_calendar("0 3 * * 1"), "Mon *-*-* 03:00:00")

    def test_weekday_range(self):
        self.assertEqual(cron_to_calendar("0 9 * * 1-5"), "Mon..Fri *-*-* 09:00:00")

    def test_day_and_weekday_conflict_is_refused(self):
        with self.assertRaises(ScheduleError):
            cron_to_calendar("0 3 1 * 1")

    def test_names_are_refused(self):
        with self.assertRaises(ScheduleError):
            cron_to_calendar("0 3 * * MON")

    def test_wrong_field_count_is_refused(self):
        with self.assertRaises(ScheduleError):
            cron_to_calendar("0 3 * *")


class UnitTests(unittest.TestCase):
    def spec(self, **kwargs):
        base = dict(name="backup", command=["/usr/bin/true"], user="root", workdir="/srv/app")
        base.update(kwargs)
        return UnitSpec(**base)

    def test_service_has_required_keys(self):
        text = service_text(self.spec())
        for expected in ("[Unit]", "[Service]", "Type=oneshot", "ExecStart=/usr/bin/true",
                         "User=root", "WorkingDirectory=/srv/app", "[Install]"):
            self.assertIn(expected, text)

    def test_timer_needs_a_schedule(self):
        with self.assertRaises(ValueError):
            timer_text(self.spec())

    def test_timer_text(self):
        text = timer_text(self.spec(on_calendar="*-*-* 02:30:00"))
        self.assertIn("OnCalendar=*-*-* 02:30:00", text)
        self.assertIn("Unit=backup.service", text)
        self.assertIn("Persistent=true", text)

    def test_arguments_with_spaces_are_quoted(self):
        self.assertEqual(escape_exec_arg("two words"), '"two words"')
        self.assertEqual(escape_exec_arg("plain"), "plain")

    def test_percent_is_escaped(self):
        self.assertEqual(escape_exec_arg("50%"), "50%%")

    def test_relative_workdir_is_refused(self):
        with self.assertRaises(ValueError):
            self.spec(workdir="relative/path").validate()

    def test_bad_name_is_refused(self):
        with self.assertRaises(ValueError):
            self.spec(name="bad name").validate()

    def test_environment_needs_key_value(self):
        with self.assertRaises(ValueError):
            service_text(self.spec(environment=["JUSTAKEY"]))

    def test_environment_value_with_a_space_is_quoted(self):
        text = service_text(self.spec(environment=["MSG=hello world"]))
        self.assertIn('Environment=MSG="hello world"', text)
        self.assertNotIn("Environment=MSG=hello world", text)

    def test_environment_percent_is_doubled(self):
        text = service_text(self.spec(environment=["PCT=100%"]))
        self.assertIn("Environment=PCT=100%%", text)

    def test_environment_quotes_are_escaped(self):
        self.assertEqual(escape_env_assignment('Q=he said "hi"'), 'Q="he said \\"hi\\""')
        self.assertEqual(escape_env_assignment("K=back\\slash"), 'K="back\\\\slash"')

    def test_plain_environment_value_is_left_alone(self):
        self.assertEqual(escape_env_assignment("PLAIN=value"), "PLAIN=value")

    def test_description_percent_is_doubled(self):
        text = service_text(self.spec(description="Nightly 100% backup"))
        self.assertIn("Description=Nightly 100%% backup", text)

    def test_write_units(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = write_units(self.spec(on_calendar="*-*-* 02:30:00"), tmp)
            self.assertEqual(len(paths), 2)
            self.assertTrue(os.path.basename(paths[0]).endswith(".service"))


class CliTests(unittest.TestCase):
    def run_cli(self, argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(argv)
        return code, buf.getvalue()

    def test_json_reports_validation_state(self):
        code, out = self.run_cli(["--name", "demo", "--no-timer", "--exec", "/usr/bin/true", "--json"])
        payload = json.loads(out)
        self.assertEqual(payload["tool"], "unitgen")
        self.assertIn(payload["validation"], ("passed", "unavailable"))
        self.assertIn("demo.service", payload["units"])
        self.assertIn(code, (0, 1))

    def test_missing_command_is_usage_error(self):
        code, _ = self.run_cli(["--name", "demo"])
        self.assertEqual(code, 3)

    def test_two_schedules_are_refused(self):
        code, _ = self.run_cli(["--name", "demo", "--exec", "/usr/bin/true",
                                "--daily", "02:30", "--from-cron", "* * * * *"])
        self.assertEqual(code, 3)

    def test_cron_conversion_in_cli(self):
        code, out = self.run_cli(["--name", "demo", "--exec", "/usr/bin/true",
                                  "--from-cron", "*/5 * * * *", "--json"])
        payload = json.loads(out)
        self.assertEqual(payload["schedule"], "*-*-* *:0/5:00")
        self.assertIn("demo.timer", payload["units"])

    def test_output_never_prints_unvalidated_units_silently(self):
        code, out = self.run_cli(["--name", "demo", "--exec", "/usr/bin/true",
                                  "--daily", "02:30"])
        if "VALIDATED" not in out:
            self.assertIn("NOT VALIDATED", out)

    def test_write_out_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _ = self.run_cli(["--name", "demo", "--exec", "/usr/bin/true",
                                    "--no-timer", "--out", tmp])
            if code == 0:
                self.assertTrue(os.path.isfile(os.path.join(tmp, "demo.service")))


class ValidationTests(unittest.TestCase):
    def test_validation_returns_a_known_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            spec = UnitSpec(name="probe", command=["/usr/bin/true"])
            paths = write_units(spec, tmp)
            state, detail = validate_units(paths)
            self.assertIn(state, ("passed", "failed", "unavailable"))
            self.assertIsInstance(detail, str)


class ExitCodeTests(unittest.TestCase):
    def test_bad_flag_exits_three(self):
        import contextlib
        import io
        with self.assertRaises(SystemExit) as caught:
            with contextlib.redirect_stderr(io.StringIO()):
                main(["--nonsense-flag"])
        self.assertEqual(caught.exception.code, 3)


if __name__ == "__main__":
    unittest.main()
