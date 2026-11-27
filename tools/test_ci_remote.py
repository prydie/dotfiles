from __future__ import annotations

import importlib.util
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest import mock

try:
    import yaml  # noqa: F401  (proves the dependency bin/ci-remote needs is here)
except ImportError:
    # The evidence scripts run this file with python3 -S, which skips
    # site initialization and so omits the directory Debian's PyYAML lives
    # in; put it back rather than let the suite look already red.
    sys.path.append("/usr/lib/python3/dist-packages")
    import yaml  # noqa: F401

SCRIPT = Path(__file__).parents[1] / "bin" / "ci-remote"


def load_module():
    """Import bin/ci-remote, which has no .py suffix, as a module."""
    loader = SourceFileLoader("ci_remote", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    # @dataclass resolves annotations through sys.modules, so register first.
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


ci = load_module()


WORKFLOW = textwrap.dedent(
    """
    name: Pull Request
    on:
      pull_request:
        types: [opened]
    env:
      GLOBAL: workflow
    jobs:
      Static:
        runs-on: ubuntu-latest
        env:
          SCOPE: job
        steps:
        - name: Checkout
          uses: actions/checkout@v5
        - name: Setup Go
          uses: ./.github/actions/go-cache
        - name: Lint
          run: make lint
        - name: Format check
          continue-on-error: true
          run: make lint-fmt
      Unit:
        runs-on: ubuntu-latest
        steps:
        - name: Checkout
          uses: actions/checkout@v5
        - name: Unit tests
          run: |
            echo first
            make test-unit
      Report:
        needs: [Static, Unit]
        runs-on: ubuntu-latest
        steps:
        - name: Report
          run: echo done
    """
).lstrip()


def write_workflow(root: Path, body: str = WORKFLOW, name: str = "pull-request.yaml") -> Path:
    directory = root / ".github" / "workflows"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(body, encoding="utf-8")
    return path


class WorkflowParsingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.addCleanup(self.temporary.cleanup)
        self.workflow = write_workflow(self.root)

    def jobs(self):
        return {job.key: job for job in ci.parse_workflow(self.workflow)}

    def test_keeps_only_run_steps(self) -> None:
        static = self.jobs()["Static"]
        self.assertEqual([step.name for step in static.steps], ["Lint", "Format check"])

    def test_reports_skipped_uses_steps(self) -> None:
        static = self.jobs()["Static"]
        self.assertEqual(len(static.skipped_uses), 2)
        self.assertIn("actions/checkout@v5", static.skipped_uses[0])

    def test_marks_continue_on_error_steps_advisory(self) -> None:
        static = self.jobs()["Static"]
        self.assertFalse(static.steps[0].continue_on_error)
        self.assertTrue(static.steps[1].continue_on_error)

    def test_merges_workflow_and_job_environment(self) -> None:
        static = self.jobs()["Static"]
        self.assertEqual(static.env, {"GLOBAL": "workflow", "SCOPE": "job"})
        self.assertEqual(self.jobs()["Unit"].env, {"GLOBAL": "workflow"})

    def test_preserves_multi_line_run_blocks(self) -> None:
        unit = self.jobs()["Unit"]
        self.assertEqual(unit.steps[0].run.strip().splitlines(), ["echo first", "make test-unit"])

    def test_records_needs(self) -> None:
        self.assertEqual(self.jobs()["Report"].needs, ["Static", "Unit"])

    def test_notes_a_matrix_it_cannot_expand(self) -> None:
        workflow = write_workflow(
            self.root,
            textwrap.dedent(
                """
                jobs:
                  Matrixed:
                    strategy:
                      matrix:
                        go: ['1.25', '1.26']
                    steps:
                    - run: make test
                """
            ).lstrip(),
            name="matrix.yaml",
        )
        job = ci.parse_workflow(workflow)[0]
        self.assertTrue(any("matrix" in note for note in job.notes))

    def test_rejects_unsupported_shell(self) -> None:
        workflow = write_workflow(
            self.root,
            textwrap.dedent(
                """
                jobs:
                  Pythonic:
                    steps:
                    - name: Script
                      shell: python
                      run: print("hi")
                """
            ).lstrip(),
            name="python.yaml",
        )
        with self.assertRaises(ci.Error) as caught:
            ci.parse_workflow(workflow)
        self.assertIn("shell", str(caught.exception))

    def test_rejects_job_id_that_is_unsafe_as_a_path(self) -> None:
        workflow = write_workflow(
            self.root,
            textwrap.dedent(
                """
                jobs:
                  "../escape":
                    steps:
                    - run: make test
                """
            ).lstrip(),
            name="unsafe.yaml",
        )
        with self.assertRaises(ci.Error):
            ci.parse_workflow(workflow)

    def test_discovers_the_default_workflow(self) -> None:
        found = ci.discover_workflow(self.root, None)
        self.assertEqual(found, self.workflow)

    def test_reports_candidates_when_it_cannot_guess(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        write_workflow(root, WORKFLOW, name="release.yaml")
        with self.assertRaises(ci.Error) as caught:
            ci.discover_workflow(root, None)
        self.assertIn("release.yaml", str(caught.exception))


SECRET_GATED_WORKFLOW = textwrap.dedent(
    """
    env:
      EXAMPLE_CONFIGURED: ${{ secrets.EXAMPLE_KEY != '' && vars.EXAMPLE_ID != '' }}
    jobs:
      Build:
        steps:
        - name: Mint token
          id: token
          if: env.EXAMPLE_CONFIGURED == 'true'
          uses: example/token-action@v1
        - name: Configure token
          if: env.EXAMPLE_CONFIGURED == 'true'
          run: echo "$TOKEN"
          env:
            TOKEN: ${{ steps.token.outputs.token }}
        - name: Build
          run: make build
    """
).lstrip()


class ExpressionTest(unittest.TestCase):
    def fold(self, body: str) -> str:
        ref = ci.classify(body, {}, set(), 1)
        self.assertEqual(ref.kind, "value")
        return ref.a

    def test_operators(self) -> None:
        for body, want in [
            ("'a' == 'a'", "true"),
            ("'a' != 'a'", "false"),
            ("!''", "true"),
            ("!'x'", "false"),
            ("true && false", "false"),
            ("false || true", "true"),
            ("!(true && false)", "true"),
            ("(false || true) && false", "false"),
            ("true || false && false", "true"),
        ]:
            with self.subTest(body=body):
                self.assertEqual(self.fold(body), want)

    def test_and_or_return_operand_values(self) -> None:
        self.assertEqual(self.fold("'' || 'fallback'"), "fallback")
        self.assertEqual(self.fold("'first' && 'second'"), "second")
        self.assertEqual(self.fold("0 && 'never'"), "0")

    def test_literals_and_coercion(self) -> None:
        for body, want in [
            ("'it''s'", "it's"),
            ("42", "42"),
            ("0x10 == 16", "true"),
            ("1 == '1'", "true"),
            ("true == 1", "true"),
            ("null == ''", "true"),
            ("'abc' == 0", "false"),
            ("'ABC' == 'abc'", "true"),
        ]:
            with self.subTest(body=body):
                self.assertEqual(self.fold(body), want)

    def test_secrets_and_vars_read_empty(self) -> None:
        ref = ci.classify("secrets.EXAMPLE_KEY", {}, set(), 1)
        self.assertEqual((ref.kind, ref.a), ("value", ""))
        body = "secrets.EXAMPLE_KEY != '' && vars.EXAMPLE_ID != ''"
        ref = ci.classify(body, {}, set(), 0)
        self.assertEqual(ref.a, "false")
        self.assertEqual(ref.b, "secrets.EXAMPLE_KEY, vars.EXAMPLE_ID")

    def test_unsupported_constructs_are_named(self) -> None:
        for body, named in [
            ("fromJSON('[]')", "function fromJSON()"),
            ("vars.EXAMPLE_ID < 2", "'<'"),
            ("github.sha == 'x'", "github.sha"),
            ('"double"', "cannot parse"),
            ("(true", "unbalanced"),
        ]:
            with self.subTest(body=body):
                with self.assertRaises(ci.Unsupported) as caught:
                    ci.classify(body, {}, set(), 1)
                self.assertIn(named, str(caught.exception))


class StepConditionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.addCleanup(self.temporary.cleanup)

    def parse(self, body: str):
        return ci.parse_workflow(write_workflow(self.root, body))[0]

    def test_env_gate_skips_steps_without_secrets(self) -> None:
        job = self.parse(SECRET_GATED_WORKFLOW)
        self.assertEqual([step.name for step in job.steps], ["Build"])
        self.assertTrue(any("Configure token (if:" in s for s in job.skipped_if))
        self.assertEqual(ci.coverage_record([job], frozenset())["skipped_if"], 1)
        self.assertFalse([step for step in job.steps if step.error])
        self.assertIn(
            "export EXAMPLE_CONFIGURED=false",
            ci.template_exports(job.env_templates, "/run", job, {}),
        )
        self.assertTrue(any("secrets.EXAMPLE_KEY" in note for note in job.notes))

    def test_true_gate_runs_the_step(self) -> None:
        job = self.parse(SECRET_GATED_WORKFLOW.replace("== 'true'", "== 'FALSE'"))
        names = [step.name for step in job.steps]
        self.assertEqual(names, ["Configure token", "Build"])
        # The gated step now reads a skipped `uses:` step, which fails loudly.
        self.assertIn("uses:", job.steps[0].error)

    def test_condition_it_cannot_decide_still_runs(self) -> None:
        job = self.parse(
            textwrap.dedent(
                """
                jobs:
                  Build:
                    steps:
                    - name: Set flag
                      run: echo "FLAG=on" >> "$GITHUB_ENV"
                    - name: Flagged
                      if: env.FLAG == 'on'
                      run: echo flagged
                    - name: Cleanup
                      if: ${{ always() }}
                      run: echo cleanup
                """
            )
        )
        self.assertEqual(len(job.steps), 3)
        self.assertTrue(any("FLAG is only known at run time" in n for n in job.notes))
        self.assertTrue(any("function always()" in n for n in job.notes))

    def test_true_decision_from_an_absent_secret_is_noted(self) -> None:
        job = self.parse(
            textwrap.dedent(
                """
                jobs:
                  Build:
                    steps:
                    - name: Anonymous pulls
                      if: secrets.EXAMPLE_KEY == ''
                      run: echo anonymous
                """
            )
        )
        self.assertEqual(len(job.steps), 1)
        self.assertTrue(any("runs because secrets.EXAMPLE_KEY" in n for n in job.notes))

    def test_only_string_env_values_decide(self) -> None:
        job = self.parse(
            textwrap.dedent(
                """
                env:
                  FLAG: yes
                jobs:
                  Build:
                    steps:
                    - name: Flagged
                      if: env.FLAG == 'yes'
                      run: echo flagged
                    - name: Undefined
                      if: env.UNSET == ''
                      run: echo unset
                """
            )
        )
        self.assertEqual(len(job.steps), 2)
        self.assertTrue(any("env.FLAG is only known" in n for n in job.notes))
        self.assertTrue(any("env.UNSET is only known" in n for n in job.notes))

    def test_unsupported_job_env_fails_its_steps_by_name(self) -> None:
        body = SECRET_GATED_WORKFLOW.replace("secrets.EXAMPLE_KEY", "matrix.key")
        job = self.parse(body)
        self.assertTrue(job.steps)
        for step in job.steps:
            self.assertIn("matrix.key", step.error)
            self.assertIn("exit 2", ci.step_template_text(step))


class JobOrderingTest(unittest.TestCase):
    def make(self, key, needs):
        return ci.Job(
            key=key,
            name=key,
            timeout_minutes=None,
            needs=needs,
            steps=[],
            env={},
            working_directory=None,
            continue_on_error=False,
            skipped_uses=[],
            notes=[],
        )

    def test_groups_independent_jobs_into_one_wave(self) -> None:
        waves = ci.order_jobs([self.make("A", []), self.make("B", [])])
        self.assertEqual([[job.key for job in wave] for wave in waves], [["A", "B"]])

    def test_orders_dependants_into_later_waves(self) -> None:
        jobs = [self.make("C", ["A", "B"]), self.make("A", []), self.make("B", [])]
        waves = ci.order_jobs(jobs)
        self.assertEqual([[job.key for job in wave] for wave in waves], [["A", "B"], ["C"]])

    def test_ignores_needs_on_unselected_jobs(self) -> None:
        waves = ci.order_jobs([self.make("C", ["A"])])
        self.assertEqual([[job.key for job in wave] for wave in waves], [["C"]])

    def test_rejects_a_cycle(self) -> None:
        with self.assertRaises(ci.Error):
            ci.order_jobs([self.make("A", ["B"]), self.make("B", ["A"])])


class HostConfigTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.config = Path(self.temporary.name) / "ci-remote"
        self.config.mkdir(parents=True)
        os.environ["XDG_CONFIG_HOME"] = self.temporary.name
        self.addCleanup(os.environ.pop, "XDG_CONFIG_HOME", None)
        os.environ.pop("CI_REMOTE_HOST", None)

    def write(self, body: str, name: str = "hosts.conf") -> None:
        (self.config / name).write_text(textwrap.dedent(body).lstrip(), encoding="utf-8")

    def test_reads_hosts_and_default(self) -> None:
        self.write(
            """
            [defaults]
            host = big

            [big]
            ssh = big.example
            prelude = export PATH=/opt/go/bin:$PATH
            parallel = 9
            keep_runs = 30
            stale_run_hours = 7
            env = GOFLAGS=-count=1 CGO_ENABLED=0
            """
        )
        hosts, default_host = ci.load_hosts()
        self.assertEqual(default_host, "big")
        self.assertEqual(hosts["big"].ssh_target, "big.example")
        self.assertEqual(hosts["big"].parallel, 9)
        self.assertEqual(hosts["big"].keep_runs, 30)
        self.assertEqual(hosts["big"].stale_run_hours, 7)
        self.assertEqual(hosts["big"].env, {"GOFLAGS": "-count=1", "CGO_ENABLED": "0"})

    def test_local_override_wins(self) -> None:
        self.write("[big]\nssh = shared.example\nparallel = 2\n")
        self.write("[big]\nssh = private.example\n", name="hosts.local.conf")
        hosts, _ = ci.load_hosts()
        self.assertEqual(hosts["big"].ssh_target, "private.example")
        self.assertEqual(hosts["big"].parallel, 2)

    def test_ssh_target_defaults_to_section_name(self) -> None:
        self.write("[plain]\nparallel = 1\n")
        hosts, _ = ci.load_hosts()
        self.assertEqual(hosts["plain"].ssh_target, "plain")

    def test_unknown_host_lists_the_known_ones(self) -> None:
        self.write("[a]\n\n[b]\n")
        with self.assertRaises(ci.Error) as caught:
            ci.resolve_host("c")
        self.assertIn("a, b", str(caught.exception))

    def test_missing_configuration_is_a_clear_error(self) -> None:
        with self.assertRaises(ci.Error) as caught:
            ci.load_hosts()
        self.assertIn("no host configuration", str(caught.exception))


class ScriptRenderingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.jobs = {job.key: job for job in ci.parse_workflow(write_workflow(self.root))}
        self.host = ci.Host(
            name="box",
            ssh="box",
            prelude="export PATH=/opt/go/bin:$PATH",
            nice="nice -n 19",
            env={"HOSTVAR": "1"},
        )

    def driver(self, key: str) -> str:
        return ci.render_job_driver(
            self.host, self.jobs[key], "/r/runs/1", "/r/ws", {}
        )

    def test_emits_prelude_and_environment(self) -> None:
        driver = self.driver("Static")
        self.assertIn("export PATH=/opt/go/bin:$PATH", driver)
        self.assertIn("export CI=true", driver)
        self.assertIn("export HOSTVAR=1", driver)
        self.assertIn("export SCOPE=job", driver)
        self.assertIn("export GLOBAL=workflow", driver)

    def test_runs_each_step_with_github_bash_semantics(self) -> None:
        driver = self.driver("Static")
        self.assertIn("bash --noprofile --norc -eo pipefail /r/runs/1/Static/step-01.sh", driver)
        # nice wraps the timeout budget, which wraps bash.
        self.assertRegex(driver, r"nice -n 19 .*timeout --kill-after.*bash --noprofile")

    def test_blocking_step_failure_stops_the_job(self) -> None:
        driver = self.driver("Static")
        blocking = driver.split('printf "\\n===== step %s =====\\n"')[1]
        self.assertIn("overall=$rc", blocking)
        self.assertIn("finish", blocking)

    def test_advisory_step_failure_does_not_stop_the_job(self) -> None:
        driver = self.driver("Static")
        advisory = driver.split('printf "\\n===== step %s =====\\n"')[2]
        self.assertIn("continue-on-error", advisory)
        self.assertNotIn("overall=$rc", advisory)

    def test_records_a_result_line_with_timings(self) -> None:
        self.assertIn('> "$RUN_DIR/Static.rc"', self.driver("Static"))
        self.assertIn('Static.started', self.driver("Static"))

    def test_dispatch_emits_one_wave_per_dependency_level(self) -> None:
        waves = ci.order_jobs(list(self.jobs.values()))
        dispatch = ci.render_dispatch("/r/runs/1", waves, parallel=4)
        self.assertIn("# wave 1", dispatch)
        self.assertIn("# wave 2", dispatch)
        self.assertLess(dispatch.index("Static Unit"), dispatch.index("Report"))
        self.assertIn("-P 4", dispatch)

    def test_generated_scripts_are_valid_shell(self) -> None:
        for key in self.jobs:
            driver = ci.render_job_driver(
                self.host, self.jobs[key], "/r/runs/1", "/r/ws", {}
            )
            result = subprocess.run(["bash", "-n"], input=driver, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, f"{key}: {result.stderr}")
        waves = ci.order_jobs(list(self.jobs.values()))
        dispatch = ci.render_dispatch("/r/runs/1", waves, parallel=4)
        result = subprocess.run(["bash", "-n"], input=dispatch, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)


class DriverExecutionTest(unittest.TestCase):
    """Run a generated driver for real, with a local directory as the workspace."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.run_dir = self.root / "run"
        self.workspace = self.root / "ws"
        (self.run_dir / "J").mkdir(parents=True)
        self.workspace.mkdir()

    def execute(self, body: str, advisory: bool = False, second: str = "echo second") -> tuple[int, str]:
        lines = ["jobs:", "  J:", "    steps:", "    - name: One"]
        if advisory:
            lines.append("      continue-on-error: true")
        lines += [
            f"      run: {body}",
            "    - name: Two",
            f"      run: {second}",
        ]
        workflow = write_workflow(self.root, "\n".join(lines) + "\n", name="exec.yaml")
        job = ci.parse_workflow(workflow)[0]
        host = ci.Host(name="local", ssh="local")
        driver = ci.render_job_driver(host, job, str(self.run_dir), str(self.workspace), {})
        (self.run_dir / "J" / "run.sh").write_text(driver, encoding="utf-8")
        for step in job.steps:
            (self.run_dir / "J" / f"step-{step.index:02d}.tmpl").write_text(
                step.run + "\n", encoding="utf-8"
            )
        result = subprocess.run(
            ["bash", str(self.run_dir / "J" / "run.sh")], capture_output=True, text=True
        )
        return result.returncode, result.stdout

    def rc_file(self) -> list[str]:
        return (self.run_dir / "J.rc").read_text(encoding="utf-8").split()

    def test_successful_job_records_zero(self) -> None:
        code, output = self.execute("echo first")
        self.assertEqual(code, 0)
        self.assertIn("first", output)
        self.assertIn("second", output)
        self.assertEqual(self.rc_file()[0], "0")

    def test_failing_step_stops_the_job_and_records_its_code(self) -> None:
        code, output = self.execute("exit 3")
        self.assertEqual(code, 3)
        self.assertNotIn("second", output)
        self.assertEqual(self.rc_file()[0], "3")

    def test_advisory_step_failure_lets_the_job_pass(self) -> None:
        code, output = self.execute("exit 3", advisory=True)
        self.assertEqual(code, 0)
        self.assertIn("second", output)
        self.assertEqual(self.rc_file()[0], "0")

    def test_rc_file_carries_start_and_end_stamps(self) -> None:
        self.execute("echo first")
        fields = self.rc_file()
        self.assertEqual(len(fields), 3)
        self.assertLessEqual(int(fields[1]), int(fields[2]))

    def test_step_runs_inside_an_isolated_copy_not_the_workspace(self) -> None:
        (self.workspace / "marker.txt").write_text("original\n", encoding="utf-8")
        code, output = self.execute("pwd", second="echo done")
        self.assertEqual(code, 0)
        # Each job gets its own tree, so concurrent jobs cannot corrupt one
        # another's checkout the way a shared workspace allows.
        self.assertIn("tree", output)
        self.assertNotIn(f"{self.workspace}\n", output)

    def test_a_job_mutating_its_tree_cannot_affect_the_workspace(self) -> None:
        (self.workspace / "generated.yaml").write_text("before\n", encoding="utf-8")
        code, _ = self.execute(
            "rm -f generated.yaml && echo after > generated.yaml", second="echo done"
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            (self.workspace / "generated.yaml").read_text(encoding="utf-8"),
            "before\n",
            "the shared workspace must be untouched by a job's writes",
        )

    def test_isolated_tree_is_removed_when_the_job_ends(self) -> None:
        self.execute("echo hi", second="echo done")
        self.assertFalse(
            (self.run_dir / "J" / "tree").exists(),
            "job trees must not accumulate; logs are the diagnostic surface",
        )

    def test_isolated_tree_is_removed_after_a_failure_too(self) -> None:
        self.execute("exit 3")
        self.assertFalse((self.run_dir / "J" / "tree").exists())

    def test_pipefail_is_active_for_steps(self) -> None:
        code, _ = self.execute("false | cat", second="echo unreached")
        self.assertEqual(code, 1)

    def test_yaml_coerced_boolean_run_stays_a_command(self) -> None:
        # `run: true` is a YAML boolean; naive str() would emit "True".
        code, _ = self.execute("true", second="echo second")
        self.assertEqual(code, 0)


class StatusParsingTest(unittest.TestCase):
    """fetch_status shells out; stub ssh so the parser is what is under test."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        os.environ["PATH"] = f"{self.bin}{os.pathsep}{os.environ['PATH']}"
        self.original_path = os.environ["PATH"]
        self.addCleanup(self.restore_path)

    def restore_path(self) -> None:
        os.environ["PATH"] = self.original_path.split(os.pathsep, 1)[1]

    def stub_ssh(self, payload: str) -> None:
        script = self.bin / "ssh"
        script.write_text(
            "#!/bin/sh\ncat <<'EOF'\n" + payload + "\nEOF\n", encoding="utf-8"
        )
        script.chmod(0o755)

    def test_a_job_waiting_on_admission_reports_queue_not_run(self) -> None:
        # The probe must actually emit Q lines; a job blocked on a lock
        # otherwise reads as RUN and its wait is mistaken for work.
        self.stub_ssh("N 1000\nQ Envtest 900\nQ Race 900\nS Race 950")
        state = ci.fetch_status(ci.Host(name="h", ssh="h"), "/r")
        manifest = {"jobs": ["Envtest", "Race"], "advisory": []}
        self.assertEqual(ci.job_state(manifest, state, "Envtest"), ("QUEUE", "1m40s"))
        # Race was admitted, so it times from its start, not from queueing.
        self.assertEqual(ci.job_state(manifest, state, "Race"), ("RUN", "50s"))

    def test_parses_running_and_finished_jobs(self) -> None:
        self.stub_ssh("N 1000\nS Unit 900\nS Race 950\nR Unit 0 900 940")
        state = ci.fetch_status(ci.Host(name="h", ssh="h"), "/r")
        self.assertEqual(state["now"], 1000)
        self.assertEqual(state["results"]["Unit"], {"rc": 0, "start": 900, "end": 940})
        self.assertIsNone(state["finished"])

        manifest = {"jobs": ["Unit", "Race", "Build"], "advisory": []}
        self.assertEqual(ci.job_state(manifest, state, "Unit"), ("PASS", "40s"))
        self.assertEqual(ci.job_state(manifest, state, "Race"), ("RUN", "50s"))
        self.assertEqual(ci.job_state(manifest, state, "Build"), ("PEND", "-"))

    def test_marks_advisory_job_failures(self) -> None:
        self.stub_ssh("N 100\nS Fmt 10\nR Fmt 1 10 70\nF 70")
        state = ci.fetch_status(ci.Host(name="h", ssh="h"), "/r")
        self.assertEqual(state["finished"], 70)
        strict = {"jobs": ["Fmt"], "advisory": []}
        soft = {"jobs": ["Fmt"], "advisory": ["Fmt"]}
        self.assertEqual(ci.job_state(strict, state, "Fmt"), ("FAIL", "1m00s"))
        self.assertEqual(ci.job_state(soft, state, "Fmt")[0], "FAIL(advisory)")

    def test_rejects_a_malformed_completion_marker(self) -> None:
        self.stub_ssh("N 100\nF %s")

        with self.assertRaisesRegex(ci.Error, "invalid finished marker.*%s"):
            ci.fetch_status(ci.Host(name="h", ssh="h"), "/r")


class GitIgnoreTest(unittest.TestCase):
    """The exclude list must match git's view, negations included."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.git("init", "-q")

    def git(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", "-C", str(self.root), *args], capture_output=True, text=True
        )

    def touch(self, relative: str) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x\n", encoding="utf-8")

    def test_respects_a_reinclusion_negation(self) -> None:
        # The shape that broke a real run: ignore a directory, re-include part
        # of it, and track files under the re-included part.
        (self.root / ".gitignore").write_text(
            "/.claude/*\n!/.claude/skills/\nbuild/\n", encoding="utf-8"
        )
        self.touch(".claude/settings.json")
        self.touch(".claude/skills/dev/SKILL.md")
        self.touch("build/artifact.o")
        self.touch("src/main.go")

        ignored = ci.git_ignored_paths(self.root)
        self.assertIn(".claude/settings.json", ignored)
        self.assertIn("build/", ignored)
        # The re-included, tracked path must NOT be excluded from the sync.
        self.assertNotIn(".claude/skills/", ignored)
        self.assertNotIn(".claude/skills/dev/SKILL.md", ignored)
        self.assertNotIn("src/main.go", ignored)

    def test_collapses_a_wholly_ignored_directory(self) -> None:
        (self.root / ".gitignore").write_text("vendor/\n", encoding="utf-8")
        self.touch("vendor/a/one.go")
        self.touch("vendor/b/two.go")
        self.assertEqual(ci.git_ignored_paths(self.root), ["vendor/"])

    def test_reports_a_git_failure(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        with self.assertRaises(ci.Error):
            ci.git_ignored_paths(Path(temporary.name) / "not-a-repo")


class LaunchTest(unittest.TestCase):
    def require_systemd_user(self) -> None:
        if not shutil.which("systemctl") or not shutil.which("systemd-run"):
            self.skipTest("systemd user tools are unavailable")
        result = subprocess.run(
            ["systemctl", "--user", "show", "--property=Version", "--value"],
            text=True,
            capture_output=True,
            check=False,
        )
        if result.returncode != 0:
            self.skipTest("systemd user manager is unavailable")

    def test_launches_the_dispatcher_in_a_transient_service(self) -> None:
        launch = ci.render_launch("/r/runs/1")
        self.assertIn("systemd-run --user --quiet --collect", launch)
        self.assertIn("--property=KillMode=control-group", launch)
        self.assertIn("--property=TimeoutStopSec=1s", launch)
        self.assertIn("--property=ExecStopPost=", launch)
        self.assertNotIn("--wait", launch)
        self.assertIn("/r/runs/1/dispatch.sh", launch)
        self.assertIn("< /dev/null", launch)
        self.assertIn(": > launching", launch)
        self.assertLess(launch.index("dispatch.unit"), launch.index("systemd-run"))
        self.assertEqual(
            subprocess.run(["bash", "-n"], input=launch, text=True).returncode, 0
        )

    def test_detaches_for_real(self) -> None:
        """Run the launch shape locally: the shell must exit while work runs."""
        self.require_systemd_user()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        (root / "dispatch.sh").write_text(
            f"sleep 5\ntouch {root}/done\n", encoding="utf-8"
        )
        # bash -s, exactly as ssh_run invokes it remotely.
        result = subprocess.run(
            ["bash", "-s"],
            input=ci.render_launch(str(root)),
            text=True,
            capture_output=True,
            timeout=3,  # must return long before the 5s dispatcher finishes
        )
        self.assertEqual(result.returncode, 0)
        self.assertFalse((root / "done").exists(), "dispatcher should still run")

    def test_detached_systemd_failure_propagates(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        fake_bin = root / "bin"
        fake_bin.mkdir()
        (root / "dispatch.sh").write_text("true\n", encoding="utf-8")
        (root / "lifecycle.v2").write_text("", encoding="utf-8")
        (root / "prepared").write_text("", encoding="utf-8")
        systemd_run = fake_bin / "systemd-run"
        systemd_run.write_text("#!/bin/sh\nexit 12\n", encoding="utf-8")
        systemd_run.chmod(0o755)

        result = subprocess.run(
            ["bash", "-s"],
            input=ci.render_launch(str(root)),
            text=True,
            capture_output=True,
            check=False,
            env={**os.environ, "PATH": f"{fake_bin}:{os.environ['PATH']}"},
        )

        self.assertEqual(result.returncode, 12)
        self.assertTrue((root / "dispatch.unit").exists())
        self.assertTrue((root / "finished").exists())

    def test_replayed_launch_cannot_finish_an_active_service(self) -> None:
        self.require_systemd_user()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        started = root / "started"
        (root / "dispatch.sh").write_text(
            f"date +%s > {started}\nsleep 60\n", encoding="utf-8"
        )
        (root / "lifecycle.v2").write_text("", encoding="utf-8")
        (root / "prepared").write_text("", encoding="utf-8")
        self.addCleanup(
            subprocess.run,
            ["systemctl", "--user", "stop", ci.dispatch_unit(str(root))],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        first = subprocess.run(
            ["bash", "-s"],
            input=ci.render_launch(str(root)),
            text=True,
            capture_output=True,
            check=False,
            timeout=3,
        )
        self.assertEqual(first.returncode, 0, first.stderr)
        for _ in range(40):
            if started.exists():
                break
            time.sleep(0.05)
        self.assertTrue(started.exists())

        replay = subprocess.run(
            ["bash", "-s"],
            input=ci.render_launch(str(root)),
            text=True,
            capture_output=True,
            check=False,
            timeout=3,
        )

        self.assertNotEqual(replay.returncode, 0)
        self.assertFalse((root / "finished").exists())
        self.assertEqual(
            subprocess.run(
                [
                    "systemctl",
                    "--user",
                    "is-active",
                    ci.dispatch_unit(str(root)),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            ).returncode,
            0,
        )
        cancelled = subprocess.run(
            ["bash", "-s"],
            input=ci.render_cancel(str(root)),
            text=True,
            capture_output=True,
            check=False,
            timeout=3,
        )
        self.assertEqual(cancelled.returncode, 0, cancelled.stderr)
        self.assertTrue((root / "finished").exists())

    def test_failed_registration_preserves_claim_when_unit_may_exist(self) -> None:
        for name, show_body in (
            ("loaded", "printf 'loaded\\n'"),
            ("unproven", "exit 1"),
        ):
            with self.subTest(name=name):
                temporary = tempfile.TemporaryDirectory()
                self.addCleanup(temporary.cleanup)
                root = Path(temporary.name)
                fake_bin = root / "bin"
                fake_bin.mkdir()
                (root / "dispatch.sh").write_text("true\n", encoding="utf-8")
                (root / "lifecycle.v2").write_text("", encoding="utf-8")
                (root / "prepared").write_text("", encoding="utf-8")
                systemd_run = fake_bin / "systemd-run"
                systemd_run.write_text("#!/bin/sh\nexit 12\n", encoding="utf-8")
                systemd_run.chmod(0o755)
                systemctl = fake_bin / "systemctl"
                systemctl.write_text(
                    f"#!/bin/sh\n{show_body}\n", encoding="utf-8"
                )
                systemctl.chmod(0o755)

                result = subprocess.run(
                    ["bash", "-s"],
                    input=ci.render_launch(str(root)),
                    text=True,
                    capture_output=True,
                    check=False,
                    env={**os.environ, "PATH": f"{fake_bin}:{os.environ['PATH']}"},
                )

                self.assertNotEqual(result.returncode, 0)
                self.assertFalse((root / "finished").exists())

    def test_attached_job_uses_the_same_transient_service_boundary(self) -> None:
        launch = ci.render_attached_launch("/r/runs/1", "Unit")
        self.assertIn("systemd-run --user --quiet --collect", launch)
        self.assertIn("--property=KillMode=control-group", launch)
        self.assertIn('tail --pid="$main_pid"', launch)
        self.assertIn("/r/runs/1/Unit/run.sh", launch)
        self.assertIn("> /r/runs/1/Unit.log 2>&1", launch)
        self.assertLess(launch.index("dispatch.unit"), launch.index("systemd-run"))
        self.assertEqual(
            subprocess.run(
                ["bash", "-n"], input=launch, text=True, check=False
            ).returncode,
            0,
        )

    def test_completed_run_reaps_daemonized_descendants(self) -> None:
        """A process cannot escape run cleanup by starting a new session."""
        self.require_systemd_user()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        child_pid = root / "child.pid"
        (root / "dispatch.sh").write_text(
            "setsid bash -c 'trap \"\" TERM; sleep 60' &\n"
            f"echo $! > {child_pid}\n",
            encoding="utf-8",
        )

        pid = None
        try:
            result = subprocess.run(
                ["bash", "-s"],
                input=ci.render_launch(str(root)),
                text=True,
                capture_output=True,
                check=False,
                timeout=3,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            for _ in range(40):
                if child_pid.exists():
                    pid = int(child_pid.read_text(encoding="utf-8"))
                    break
                time.sleep(0.05)
            self.assertIsNotNone(pid, "dispatcher did not publish its child pid")

            for _ in range(40):
                if not Path(f"/proc/{pid}").exists():
                    break
                time.sleep(0.05)
            self.assertFalse(
                Path(f"/proc/{pid}").exists(),
                "daemonized descendant survived the completed run",
            )
            for _ in range(40):
                if (root / "finished").exists():
                    break
                time.sleep(0.05)
            self.assertTrue((root / "finished").exists())
            finished = (root / "finished").read_text(encoding="utf-8").strip()
            self.assertTrue(finished.isdecimal(), finished)
            self.assertGreater(int(finished), 0)
        finally:
            if pid is not None and Path(f"/proc/{pid}").exists():
                os.kill(pid, signal.SIGKILL)

    def test_cancel_reaps_daemonized_descendants(self) -> None:
        self.require_systemd_user()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        child_pid = root / "child.pid"
        (root / "dispatch.sh").write_text(
            "setsid bash -c 'trap \"\" TERM; sleep 60' &\n"
            f"echo $! > {child_pid}\n"
            "sleep 60\n",
            encoding="utf-8",
        )

        pid = None
        try:
            subprocess.run(
                ["bash", "-s"],
                input=ci.render_launch(str(root)),
                text=True,
                capture_output=True,
                check=True,
                timeout=3,
            )
            for _ in range(40):
                if child_pid.exists():
                    pid = int(child_pid.read_text(encoding="utf-8"))
                    break
                time.sleep(0.05)
            self.assertIsNotNone(pid, "dispatcher did not publish its child pid")

            result = subprocess.run(
                ["bash", "-s"],
                input=ci.render_cancel(str(root)),
                text=True,
                capture_output=True,
                check=False,
                timeout=3,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(Path(f"/proc/{pid}").exists())
            self.assertTrue((root / "finished").exists())
        finally:
            if pid is not None and Path(f"/proc/{pid}").exists():
                os.kill(pid, signal.SIGKILL)

    def test_timed_out_job_reaps_daemonized_descendants(self) -> None:
        self.require_systemd_user()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        run_dir = root / "run"
        workspace = root / "workspace"
        job_dir = run_dir / "J"
        job_dir.mkdir(parents=True)
        workspace.mkdir()
        child_pid = run_dir / "child.pid"
        step = ci.Step(
            index=1,
            name="leaky envtest analogue",
            run=(
                "setsid bash -c 'trap \"\" TERM; sleep 60' &\n"
                f"echo $! > {child_pid}\n"
                "wait\n"
            ),
            shell="bash",
            env={},
            working_directory=None,
            continue_on_error=False,
        )
        job = ci.Job(
            key="J",
            name="J",
            timeout_minutes=1,
            needs=[],
            steps=[step],
            env={},
            working_directory=None,
            continue_on_error=False,
            skipped_uses=[],
            notes=[],
        )
        driver = ci.render_job_driver(
            ci.Host(name="local", ssh="local", isolate_jobs=False),
            job,
            str(run_dir),
            str(workspace),
            {},
        ).replace("JOB_TIMEOUT=60", "JOB_TIMEOUT=1")
        (job_dir / "run.sh").write_text(driver, encoding="utf-8")
        (job_dir / "step-01.tmpl").write_text(step.run, encoding="utf-8")

        pid = None
        try:
            result = subprocess.run(
                ["bash", "-s"],
                input=ci.render_attached_launch(str(run_dir), "J"),
                text=True,
                capture_output=True,
                check=False,
                timeout=5,
            )
            self.assertNotEqual(result.returncode, 0)
            pid = int(child_pid.read_text(encoding="utf-8"))
            self.assertFalse(
                Path(f"/proc/{pid}").exists(),
                "daemonized descendant survived the job timeout",
            )
            self.assertTrue((run_dir / "finished").exists())
        finally:
            if pid is not None and Path(f"/proc/{pid}").exists():
                os.kill(pid, signal.SIGKILL)

    def test_attached_client_loss_does_not_finish_a_live_job(self) -> None:
        self.require_systemd_user()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        job_dir = root / "J"
        job_dir.mkdir()
        started = root / "started"
        (job_dir / "run.sh").write_text(
            f"date +%s > {started}\n"
            "sleep 1\n"
            f"printf '0 1 2\\n' > {root}/J.rc\n",
            encoding="utf-8",
        )
        script = root / "attached.sh"
        script.write_text(ci.render_attached_launch(str(root), "J"), encoding="utf-8")
        process = subprocess.Popen(
            ["bash", str(script)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            for _ in range(40):
                if started.exists():
                    break
                time.sleep(0.05)
            self.assertTrue(started.exists())
            self.assertTrue((root / "dispatch.unit").exists())
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=2)
            self.assertFalse(
                (root / "finished").exists(),
                "client loss must not release a workspace while its job runs",
            )
            for _ in range(60):
                if (root / "finished").exists():
                    break
                time.sleep(0.05)
            self.assertTrue((root / "finished").exists())
        finally:
            subprocess.run(
                ["systemctl", "--user", "stop", ci.dispatch_unit(str(root))],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )

    def test_cancel_during_unit_registration_does_not_mark_finished(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        (root / "launching").write_text("", encoding="utf-8")

        result = subprocess.run(
            ["bash", "-s"],
            input=ci.render_cancel(str(root)),
            text=True,
            capture_output=True,
            check=False,
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((root / "finished").exists())

    def test_cancel_releases_claim_after_pre_execution_transport_failure(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        fake_bin = root / "bin"
        fake_bin.mkdir()
        (root / "dispatch.unit").write_text(
            ci.dispatch_unit(str(root)), encoding="utf-8"
        )
        systemctl = fake_bin / "systemctl"
        systemctl.write_text(
            "#!/bin/sh\n"
            "case \"$*\" in\n"
            "  *' stop '*) exit 5 ;;\n"
            "  *'--property=LoadState'*) printf 'not-found\\n'; exit 0 ;;\n"
            "esac\n"
            "exit 1\n",
            encoding="utf-8",
        )
        systemctl.chmod(0o755)

        result = subprocess.run(
            ["bash", "-s"],
            input=ci.render_cancel(str(root)),
            text=True,
            capture_output=True,
            check=False,
            env={**os.environ, "PATH": f"{fake_bin}:{os.environ['PATH']}"},
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((root / "finished").exists())

    def test_cancel_before_delayed_launch_prevents_service_registration(self) -> None:
        self.require_systemd_user()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        started = root / "started"
        (root / "dispatch.sh").write_text(
            f"date +%s > {started}\nsleep 60\n", encoding="utf-8"
        )
        (root / "dispatch.unit").write_text(
            ci.dispatch_unit(str(root)), encoding="utf-8"
        )
        (root / "prepared").write_text("", encoding="utf-8")
        launch = root / "launch.sh"
        launch.write_text(
            "sleep 0.3\n" + ci.render_launch(str(root)), encoding="utf-8"
        )
        launcher = subprocess.Popen(
            ["bash", str(launch)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            cancelled = subprocess.run(
                ["bash", "-s"],
                input=ci.render_cancel(str(root)),
                text=True,
                capture_output=True,
                check=False,
                timeout=3,
            )
            self.assertEqual(cancelled.returncode, 0, cancelled.stderr)
            self.assertNotEqual(launcher.wait(timeout=3), 0)
            self.assertTrue((root / "cancelled").exists())
            self.assertTrue((root / "finished").exists())
            self.assertFalse(started.exists())
            load_state = subprocess.run(
                [
                    "systemctl",
                    "--user",
                    "show",
                    ci.dispatch_unit(str(root)),
                    "--property=LoadState",
                    "--value",
                ],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(load_state.stdout.strip(), "not-found")
        finally:
            if launcher.poll() is None:
                os.killpg(launcher.pid, signal.SIGKILL)
                launcher.wait(timeout=2)
            subprocess.run(
                ["systemctl", "--user", "stop", ci.dispatch_unit(str(root))],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )

    def test_cancel_does_not_release_claim_when_unit_absence_is_unproven(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        fake_bin = root / "bin"
        fake_bin.mkdir()
        (root / "dispatch.unit").write_text(
            ci.dispatch_unit(str(root)), encoding="utf-8"
        )
        systemctl = fake_bin / "systemctl"
        systemctl.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        systemctl.chmod(0o755)

        result = subprocess.run(
            ["bash", "-s"],
            input=ci.render_cancel(str(root)),
            text=True,
            capture_output=True,
            check=False,
            env={**os.environ, "PATH": f"{fake_bin}:{os.environ['PATH']}"},
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((root / "finished").exists())

    def test_cancel_does_not_release_claim_when_unit_exists(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        fake_bin = root / "bin"
        fake_bin.mkdir()
        (root / "dispatch.unit").write_text(
            ci.dispatch_unit(str(root)), encoding="utf-8"
        )
        systemctl = fake_bin / "systemctl"
        systemctl.write_text(
            "#!/bin/sh\n"
            "case \"$*\" in\n"
            "  *' stop '*) exit 5 ;;\n"
            "  *'--property=LoadState'*) printf 'loaded\\n'; exit 0 ;;\n"
            "esac\n"
            "exit 1\n",
            encoding="utf-8",
        )
        systemctl.chmod(0o755)

        result = subprocess.run(
            ["bash", "-s"],
            input=ci.render_cancel(str(root)),
            text=True,
            capture_output=True,
            check=False,
            env={**os.environ, "PATH": f"{fake_bin}:{os.environ['PATH']}"},
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((root / "finished").exists())

    def test_cancel_recovers_after_launcher_dies_during_registration(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        fake_bin = root / "bin"
        fake_bin.mkdir()
        (root / "dispatch.sh").write_text("true\n", encoding="utf-8")
        (root / "dispatch.unit").write_text(
            ci.dispatch_unit(str(root)), encoding="utf-8"
        )
        (root / "lifecycle.v2").write_text("", encoding="utf-8")
        (root / "prepared").write_text("", encoding="utf-8")
        systemd_run = fake_bin / "systemd-run"
        systemd_run.write_text("#!/bin/sh\nsleep 60\n", encoding="utf-8")
        systemd_run.chmod(0o755)
        systemctl = fake_bin / "systemctl"
        systemctl.write_text(
            "#!/bin/sh\n"
            "case \"$*\" in\n"
            "  *' stop '*) exit 5 ;;\n"
            "  *'--property=LoadState'*) printf 'not-found\\n'; exit 0 ;;\n"
            "esac\n"
            "exit 1\n",
            encoding="utf-8",
        )
        systemctl.chmod(0o755)
        environment = {**os.environ, "PATH": f"{fake_bin}:{os.environ['PATH']}"}
        launcher = subprocess.Popen(
            ["bash", "-s"],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
            env=environment,
            start_new_session=True,
        )
        assert launcher.stdin is not None
        launcher.stdin.write(ci.render_launch(str(root)))
        launcher.stdin.close()
        for _ in range(40):
            if (root / "launching").exists():
                break
            time.sleep(0.05)
        self.assertTrue((root / "launching").exists())
        os.killpg(launcher.pid, signal.SIGKILL)
        launcher.wait(timeout=2)

        cancelled = subprocess.run(
            ["bash", "-s"],
            input=ci.render_cancel(str(root)),
            text=True,
            capture_output=True,
            check=False,
            env=environment,
        )

        self.assertEqual(cancelled.returncode, 0, cancelled.stderr)
        self.assertFalse((root / "launching").exists())
        self.assertTrue((root / "cancelled").exists())
        self.assertTrue((root / "finished").exists())

    def test_detached_launcher_loss_after_registration_remains_cancellable(self) -> None:
        self.require_systemd_user()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        started = root / "started"
        (root / "dispatch.sh").write_text(
            f"date +%s > {started}\nsleep 60\n", encoding="utf-8"
        )
        launch = ci.render_launch(str(root)).replace(
            "rc=$?\n", "kill -STOP $$\nrc=$?\n", 1
        )
        script = root / "launch.sh"
        script.write_text(launch, encoding="utf-8")
        process = subprocess.Popen(
            ["bash", str(script)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            for _ in range(60):
                status = Path(f"/proc/{process.pid}/status")
                if (
                    started.exists()
                    and status.exists()
                    and "State:\tT" in status.read_text(encoding="utf-8")
                ):
                    break
                time.sleep(0.05)
            self.assertTrue(started.exists())
            self.assertTrue((root / "dispatch.unit").exists())
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=2)

            result = subprocess.run(
                ["bash", "-s"],
                input=ci.render_cancel(str(root)),
                text=True,
                capture_output=True,
                check=False,
                timeout=3,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((root / "finished").exists())
        finally:
            subprocess.run(
                ["systemctl", "--user", "stop", ci.dispatch_unit(str(root))],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )


class RemoteServiceManagerTest(unittest.TestCase):
    def test_rejects_a_remote_account_without_linger(self) -> None:
        host = ci.Host(name="box", ssh="box")
        probe = subprocess.CompletedProcess([], 0, stdout="remote-user\nno\n259\n")
        with mock.patch.object(ci, "ssh_run", return_value=probe):
            with self.assertRaises(ci.Error) as caught:
                ci.check_remote_service_manager(host)

        message = str(caught.exception)
        self.assertIn("loginctl enable-linger remote-user", message)
        self.assertIn("did not claim or sync", message)

    def test_accepts_a_persistent_remote_user_manager(self) -> None:
        host = ci.Host(name="box", ssh="box")
        probe = subprocess.CompletedProcess([], 0, stdout="remote-user\nyes\n259\n")
        with mock.patch.object(ci, "ssh_run", return_value=probe):
            ci.check_remote_service_manager(host)

    def test_run_rejects_linger_before_claim_or_sync(self) -> None:
        host = ci.Host(name="box", ssh="box")
        job = ci.Job(
            key="Unit",
            name="Unit",
            timeout_minutes=None,
            needs=[],
            steps=[],
            env={},
            working_directory=None,
            continue_on_error=False,
            skipped_uses=[],
            notes=[],
        )
        job.steps.append(
            ci.Step(1, "test", "true", "bash", {}, None, False)
        )
        args = mock.Mock(
            host=None,
            workflow=None,
            job=[],
            changed=False,
            filters=None,
            base=None,
            force=False,
            take_workspace=False,
            verbose=False,
            parallel=None,
            detach=False,
        )
        with (
            mock.patch.object(ci, "resolve_host", return_value=host),
            mock.patch.object(ci, "repo_root_of", return_value=Path("/repo")),
            mock.patch.object(ci, "discover_workflow", return_value=Path("/repo/ci.yml")),
            mock.patch.object(ci, "parse_workflow", return_value=[job]),
            mock.patch.object(ci, "remote_root", return_value="/srv/ci"),
            mock.patch.object(ci, "head_description", return_value="abc"),
            mock.patch.object(
                ci,
                "check_remote_service_manager",
                side_effect=ci.Error("linger is disabled"),
            ),
            mock.patch.object(ci, "claim_workspace") as claim,
            mock.patch.object(ci, "sync_workspace") as sync,
        ):
            with self.assertRaises(ci.Error):
                ci.cmd_run(args)

        claim.assert_not_called()
        sync.assert_not_called()

    def test_run_prunes_before_measuring_free_space(self) -> None:
        # A host whose disk filled with dead runs must be reclaimed by the run
        # that would otherwise be refused for the space they hold.
        host = ci.Host(name="box", ssh="box")
        job = ci.Job(
            key="Unit",
            name="Unit",
            timeout_minutes=None,
            needs=[],
            steps=[],
            env={},
            working_directory=None,
            continue_on_error=False,
            skipped_uses=[],
            notes=[],
        )
        job.steps.append(
            ci.Step(1, "test", "true", "bash", {}, None, False)
        )
        args = mock.Mock(
            host=None,
            workflow=None,
            job=[],
            changed=False,
            filters=None,
            base=None,
            force=False,
            take_workspace=False,
            verbose=False,
            parallel=None,
            detach=False,
        )
        order = []
        with (
            mock.patch.object(ci, "resolve_host", return_value=host),
            mock.patch.object(ci, "repo_root_of", return_value=Path("/repo")),
            mock.patch.object(ci, "discover_workflow", return_value=Path("/repo/ci.yml")),
            mock.patch.object(ci, "parse_workflow", return_value=[job]),
            mock.patch.object(ci, "remote_root", return_value="/srv/ci"),
            mock.patch.object(ci, "head_description", return_value="abc"),
            mock.patch.object(ci, "check_remote_service_manager"),
            mock.patch.object(
                ci,
                "prune_remote",
                side_effect=lambda *_args: order.append("prune"),
            ),
            mock.patch.object(
                ci,
                "check_free_space",
                side_effect=ci.Error("host is low on disk"),
            ),
            mock.patch.object(ci, "claim_workspace") as claim,
        ):
            with self.assertRaises(ci.Error):
                ci.cmd_run(args)

        # With the check mocking a refusal, prune must already have happened.
        self.assertEqual(order, ["prune"])
        claim.assert_not_called()


class AttachedCommandOutcomeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.host = ci.Host(name="box", ssh="box")
        self.job = ci.Job(
            key="Unit",
            name="Unit",
            timeout_minutes=None,
            needs=[],
            steps=[],
            env={},
            working_directory=None,
            continue_on_error=False,
            skipped_uses=[],
            notes=[],
        )
        self.manifest = {
            "run_id": "r1",
            "run_dir": "/srv/ci/runs/r1",
            "jobs": ["Unit"],
            "advisory": [],
        }

    def run_with(self, transport_code: int, state: dict) -> int:
        with (
            mock.patch.object(
                ci.subprocess,
                "run",
                return_value=subprocess.CompletedProcess([], transport_code),
            ),
            mock.patch.object(ci, "fetch_status", return_value=state),
        ):
            return ci.run_attached(self.host, self.manifest, self.job)

    def test_systemd_launch_failure_is_a_tool_error(self) -> None:
        state = {
            "now": 10,
            "queued": {},
            "started": {},
            "results": {},
            "finished": 10,
        }
        self.assertEqual(self.run_with(12, state), 2)

    def test_client_loss_while_service_runs_is_a_tool_error(self) -> None:
        state = {
            "now": 10,
            "queued": {"Unit": 1},
            "started": {"Unit": 2},
            "results": {},
            "finished": None,
        }
        with mock.patch.object(ci, "release_claim") as release:
            self.assertEqual(self.run_with(255, state), 2)
        release.assert_not_called()

    def test_terminal_failure_is_a_ci_failure(self) -> None:
        state = {
            "now": 10,
            "queued": {"Unit": 1},
            "started": {"Unit": 2},
            "results": {"Unit": {"rc": 1, "start": 2, "end": 9}},
            "finished": 10,
        }
        self.assertEqual(self.run_with(255, state), 1)


class PruneTest(unittest.TestCase):
    """Retention runs for real against a local tree standing in for the box."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root / "runs").mkdir()
        (self.root / "workspaces").mkdir()

    def make_run(self, name: str, finished: bool, age_days: int = 0) -> Path:
        path = self.root / "runs" / name
        path.mkdir()
        (path / "Unit.log").write_text("x\n", encoding="utf-8")
        if finished:
            (path / "finished").write_text("1\n", encoding="utf-8")
        if age_days:
            stamp = time.time() - age_days * 86400
            os.utime(path, (stamp, stamp))
        return path

    def make_workspace(self, name: str, stamp_age_days: int | None) -> Path:
        path = self.root / "workspaces" / name
        path.mkdir()
        (path / "file.txt").write_text("x\n", encoding="utf-8")
        if stamp_age_days is not None:
            stamp = path / ci.WORKSPACE_STAMP
            stamp.write_text("", encoding="utf-8")
            when = time.time() - stamp_age_days * 86400
            os.utime(stamp, (when, when))
        return path

    def age_run(self, path: Path, age_hours: float) -> None:
        """Set a run's directory and every file in it to the given age.

        The orphan probe weighs a run's newest FILE, not the directory's
        mtime, so a test that means "an old run" must age the whole tree.
        """
        stamp = time.time() - age_hours * 3600
        for entry in [path, *path.rglob("*")]:
            os.utime(entry, (stamp, stamp))

    def make_orphan_run(self, name: str, age_hours: float) -> Path:
        """A run with no finished marker and no dispatch evidence at all.

        It predates the markers, or its dispatcher never wrote them: the
        shape the stale age must answer for, because nothing else can.
        """
        path = self.root / "runs" / name
        path.mkdir()
        (path / "Unit.log").write_text("x\n", encoding="utf-8")
        self.age_run(path, age_hours)
        return path

    def prune(
        self,
        keep: int = 2,
        ttl: int = 14,
        stale: int = 24,
        path: Path | None = None,
        dry_run: bool = False,
    ) -> str:
        script = ci.render_prune(str(self.root), keep, ttl, stale, dry_run=dry_run)
        env = os.environ
        if path is not None:
            env = {**os.environ, "PATH": f"{path}{os.pathsep}{os.environ['PATH']}"}
        result = subprocess.run(
            ["bash", "-s"], input=script, text=True, capture_output=True, env=env
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_keeps_the_newest_runs_and_drops_the_rest(self) -> None:
        old = self.make_run("r1", finished=True, age_days=9)
        mid = self.make_run("r2", finished=True, age_days=6)
        new = self.make_run("r3", finished=True, age_days=1)
        newest = self.make_run("r4", finished=True, age_days=0)
        output = self.prune(keep=2)
        self.assertFalse(old.exists())
        self.assertFalse(mid.exists())
        self.assertTrue(new.exists())
        self.assertTrue(newest.exists())
        self.assertIn("pruned run r1", output)

    def test_keeps_an_unfinished_run_touched_within_the_stale_age(self) -> None:
        # A run in flight keeps writing files, so its newest file is fresh;
        # the stale age recognises it rather than the finished marker.
        running = self.make_orphan_run("r1", age_hours=2)
        for index in range(2, 6):
            self.make_run(f"r{index}", finished=True, age_days=0)
        self.prune(keep=1)
        self.assertTrue(running.exists(), "an in-flight run must survive")

    def test_prunes_an_evidenceless_run_idle_past_the_stale_age(self) -> None:
        # Nothing on the host can be asked about a run with no dispatch
        # evidence, so its age is the only witness: past the stale age it
        # counts as gone.
        orphan = self.make_orphan_run("r1", age_hours=30)
        fresh = self.make_run("r2", finished=True, age_days=0)
        output = self.prune(keep=1)
        self.assertFalse(orphan.exists())
        self.assertTrue(fresh.exists())
        self.assertIn(
            "pruned run r1 (no dispatch evidence, idle past stale age)", output
        )

    def test_prunes_a_run_whose_tree_holds_read_only_directories(self) -> None:
        # Toolchains write read-only directories into a run's tree; rm -rf
        # alone cannot remove them, so the prune makes the files writable
        # first.
        orphan = self.make_orphan_run("r1", age_hours=30)
        locked = orphan / "Job" / "tree" / "bin" / "tool"
        locked.mkdir(parents=True)
        (locked / "f").write_text("x")
        os.utime(locked / "f", (0, 0))
        locked.chmod(0o555)
        locked.parent.chmod(0o555)
        try:
            fresh = self.make_run("r2", finished=True, age_days=0)
            output = self.prune(keep=1)
            self.assertFalse(orphan.exists())
            self.assertTrue(fresh.exists())
            self.assertIn("pruned run r1", output)
        finally:
            if locked.parent.exists():
                locked.parent.chmod(0o755)
                locked.chmod(0o755)

    def test_keeps_an_evidenceless_run_when_age_is_unprovable(self) -> None:
        # The age probe asks the host how old a run's newest file is. A
        # find that fails -- an unreadable subdirectory, a filesystem that
        # will not answer -- returns no output, and an empty answer read as
        # "idle" would delete a run that might be building. Doubt reads as
        # live, as it does for a dispatch that cannot be proven gone.
        orphan = self.make_orphan_run("r1", age_hours=30)
        unreadable = orphan / "sub"
        unreadable.mkdir()
        (unreadable / "Unit.log").write_text("x\n", encoding="utf-8")
        self.age_run(orphan, age_hours=30)
        unreadable.chmod(0o000)
        self.addCleanup(unreadable.chmod, 0o755)
        fresh = self.make_run("r2", finished=True, age_days=0)
        # A dry run judges the probe alone: a real prune would fail on the
        # unreadable directory either way and hide which verdict it reached.
        output = self.prune(keep=1, dry_run=True)
        self.assertTrue(orphan.exists(), "an unanswerable age must read as live")
        self.assertTrue(fresh.exists())
        self.assertNotIn("would prune run r1", output)

    def test_an_evidenceless_run_competes_in_keep_runs(self) -> None:
        # Recency is an orphan's grace period too: like a crashed run it
        # counts against keep_runs before it counts against the disk, and
        # however old it is, the window can be holding it.
        stale = self.make_orphan_run("r1", age_hours=30)
        older = self.make_run("r2", finished=True, age_days=3)
        newest = self.make_run("r3", finished=True, age_days=0)
        output = self.prune(keep=2)
        self.assertTrue(stale.exists())
        self.assertFalse(older.exists())
        self.assertTrue(newest.exists())
        self.assertNotIn("pruned run r1", output)

    def make_crashed_run(self, name: str, age_days: int) -> Path:
        """A run whose dispatcher died without writing the finished marker."""
        path = self.root / "runs" / name
        path.mkdir()
        (path / "Unit.log").write_text("x\n", encoding="utf-8")
        (path / "started").write_text("1234\n", encoding="utf-8")
        (path / "dispatch.unit").write_text(
            ci.dispatch_unit(str(path)) + "\n", encoding="utf-8"
        )
        # A pid no host will ever hand out: the dispatcher it recorded is
        # gone, exactly like one that died with the box.
        (path / "dispatch.pid").write_text("999999999\n", encoding="utf-8")
        if age_days:
            stamp = time.time() - age_days * 86400
            os.utime(path, (stamp, stamp))
        return path

    def systemctl_state(self, state: str | None) -> Path:
        """A fake systemctl answering the probe's unit-state queries.

        Retention asks the host's systemd whether a crashed run's transient
        unit still runs, and that answer has to be fakeable or these tests
        would depend on whichever user manager the developer happens to
        have. `None` is a query the host cannot answer at all.
        """
        bin_dir = self.root / "bin"
        bin_dir.mkdir(exist_ok=True)
        reply = "exit 1" if state is None else f"printf '%s\\n' '{state}'"
        stub = bin_dir / "systemctl"
        stub.write_text(
            "#!/bin/sh\n"
            'case "$*" in\n'
            f"  *--property=ActiveState*) {reply} ;;\n"
            "esac\n"
            "exit 0\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)
        return bin_dir

    def test_prunes_a_crashed_run_whose_dispatch_is_gone(self) -> None:
        crashed = self.make_crashed_run("r1", age_days=30)
        fresh = self.make_run("r2", finished=True, age_days=0)
        output = self.prune(keep=1, path=self.systemctl_state("inactive"))
        self.assertFalse(crashed.exists())
        self.assertTrue(fresh.exists())
        self.assertIn("pruned run r1 (dispatch gone", output)

    def test_keeps_a_crashed_run_inside_the_retention_window(self) -> None:
        # Recency is a crashed run's grace period: it counts against
        # keep_runs before it counts against the disk. The probe would say
        # gone, so only the window can be holding it.
        crashed = self.make_crashed_run("r1", age_days=1)
        fresh = self.make_run("r2", finished=True, age_days=2)
        output = self.prune(keep=2, path=self.systemctl_state("inactive"))
        self.assertTrue(crashed.exists())
        self.assertTrue(fresh.exists())
        self.assertNotIn("pruned run r1", output)

    def test_keeps_a_crashed_run_whose_dispatch_is_live(self) -> None:
        # A live dispatch is never pruned, whatever its age: the disk floor
        # is cheaper than the tree it is building in.
        live = self.make_crashed_run("r1", age_days=30)
        fresh = self.make_run("r2", finished=True, age_days=0)
        self.prune(keep=1, path=self.systemctl_state("active"))
        self.assertTrue(live.exists())
        self.assertTrue(fresh.exists())

    def test_keeps_a_crashed_run_when_liveness_is_unprovable(self) -> None:
        # A unit that will not answer proves nothing, and the run is held --
        # whatever its age, and however idle its files: any dispatch
        # evidence keeps the probe's proof rules.
        crashed = self.make_crashed_run("r1", age_days=30)
        self.age_run(crashed, age_hours=30)
        self.make_run("r2", finished=True, age_days=0)
        self.prune(keep=1, path=self.systemctl_state(None))
        self.assertTrue(crashed.exists())

    def test_a_damaged_dispatch_unit_is_held_not_queried(self) -> None:
        # `dispatch.unit` is a file on the box and may be truncated or
        # written by something else. Its contents never reach `systemctl` as
        # an argument, and a value that is not a ci-remote unit reads as
        # live, exactly like a query the host cannot answer.
        crashed = self.make_crashed_run("r1", age_days=30)
        (crashed / "dispatch.unit").write_text("$(reboot)\n", encoding="utf-8")
        self.make_run("r2", finished=True, age_days=0)
        bin_dir = self.root / "bin"
        bin_dir.mkdir(exist_ok=True)
        marker = self.root / "queried"
        (bin_dir / "systemctl").write_text(
            "#!/bin/sh\n"
            f"printf '%s\\n' \"$*\" >> {marker}\n"
            "exit 0\n",
            encoding="utf-8",
        )
        (bin_dir / "systemctl").chmod(0o755)
        self.prune(keep=1, path=bin_dir)
        self.assertTrue(crashed.exists())
        self.assertFalse(marker.exists(), "a damaged unit must not be queried")

    def test_prunes_a_crashed_run_that_recorded_only_a_pid(self) -> None:
        # Runs from before transient units recorded just a pid; a dead one
        # is as gone as a dead unit.
        crashed = self.root / "runs" / "r1"
        crashed.mkdir()
        (crashed / "Unit.log").write_text("x\n", encoding="utf-8")
        (crashed / "dispatch.pid").write_text("999999999\n", encoding="utf-8")
        stamp = time.time() - 30 * 86400
        os.utime(crashed, (stamp, stamp))
        fresh = self.make_run("r2", finished=True, age_days=0)
        self.prune(keep=1)
        self.assertFalse(crashed.exists())
        self.assertTrue(fresh.exists())

    def test_keeps_a_crashed_run_whose_recorded_pid_still_runs(self) -> None:
        # The pre-unit liveness record still binds: a pid still running
        # dispatch.sh holds its run.
        live = self.root / "runs" / "r1"
        live.mkdir()
        (live / "Unit.log").write_text("x\n", encoding="utf-8")
        dispatcher = live / "dispatch.sh"
        dispatcher.write_text("sleep 30\n", encoding="utf-8")
        process = subprocess.Popen(
            ["bash", str(dispatcher)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            (live / "dispatch.pid").write_text(f"{process.pid}\n", encoding="utf-8")
            stamp = time.time() - 30 * 86400
            os.utime(live, (stamp, stamp))
            fresh = self.make_run("r2", finished=True, age_days=0)
            self.prune(keep=1)
            self.assertTrue(live.exists())
            self.assertTrue(fresh.exists())
        finally:
            process.kill()
            process.wait(timeout=5)

    def test_keeps_a_live_run_whatever_its_age(self) -> None:
        # Any dispatch evidence keeps today's proof rules: a live dispatch
        # is never weighed against the stale age, even when every file in
        # the run is older than it.
        live = self.make_crashed_run("r1", age_days=0)
        self.age_run(live, age_hours=30)
        self.make_run("r2", finished=True, age_days=0)
        self.prune(keep=1, path=self.systemctl_state("active"))
        self.assertTrue(live.exists())

    def test_dry_run_names_each_candidate_and_deletes_nothing(self) -> None:
        crashed = self.make_crashed_run("r1", age_days=30)
        orphan = self.make_orphan_run("r1b", age_hours=30)
        finished = self.make_run("r2", finished=True, age_days=20)
        fresh = self.make_run("r3", finished=True, age_days=0)
        stale = self.make_workspace("repo-aaaa", stamp_age_days=30)
        output = self.prune(
            keep=1, ttl=14, path=self.systemctl_state("inactive"), dry_run=True
        )
        for kept in (crashed, orphan, finished, fresh, stale):
            self.assertTrue(kept.exists())
        self.assertIn("would prune run r1 (dispatch gone", output)
        self.assertIn(
            "would prune run r1b (no dispatch evidence, idle past stale age)",
            output,
        )
        self.assertIn("would prune run r2 (finished)", output)
        self.assertIn("would prune workspace repo-aaaa", output)
        self.assertNotIn("would prune run r3", output)

    def test_drops_workspaces_unused_past_the_ttl(self) -> None:
        stale = self.make_workspace("repo-aaaa", stamp_age_days=30)
        fresh = self.make_workspace("repo-bbbb", stamp_age_days=1)
        output = self.prune(ttl=14)
        self.assertFalse(stale.exists())
        self.assertTrue(fresh.exists())
        self.assertIn("pruned workspace repo-aaaa", output)

    def test_keeps_an_unstamped_workspace(self) -> None:
        # No stamp means unknown age; deleting it would be a guess.
        unstamped = self.make_workspace("repo-cccc", stamp_age_days=None)
        self.prune(ttl=1)
        self.assertTrue(unstamped.exists())

    def test_zero_disables_each_policy(self) -> None:
        run = self.make_run("r1", finished=True, age_days=99)
        orphan = self.make_orphan_run("r2", age_hours=99)
        workspace = self.make_workspace("repo-aaaa", stamp_age_days=99)
        script = ci.render_prune(str(self.root), 0, 0, 0)
        subprocess.run(["bash", "-s"], input=script, text=True, capture_output=True)
        self.assertTrue(run.exists())
        self.assertTrue(orphan.exists())
        self.assertTrue(workspace.exists())

    def test_zero_stale_hours_keeps_evidenceless_runs(self) -> None:
        # Disabling the stale age restores holding a run nothing can be
        # asked about: its age answers nothing on its own.
        orphan = self.make_orphan_run("r1", age_hours=99)
        fresh = self.make_run("r2", finished=True, age_days=0)
        output = self.prune(keep=1, stale=0)
        self.assertTrue(orphan.exists())
        self.assertTrue(fresh.exists())
        self.assertNotIn("pruned run r1", output)

    def test_survives_a_missing_root(self) -> None:
        script = ci.render_prune(str(self.root / "absent"), 2, 14, 24)
        result = subprocess.run(
            ["bash", "-s"], input=script, text=True, capture_output=True
        )
        self.assertEqual(result.returncode, 0, result.stderr)


class AdmissionControlTest(unittest.TestCase):
    """Host-wide limits, which `parallel` alone cannot provide."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.jobs = {
            job.key: job for job in ci.parse_workflow(write_workflow(self.root))
        }

    def driver(self, key: str, **host_kwargs) -> str:
        host = ci.Host(name="box", ssh="box", **host_kwargs)
        return ci.render_job_driver(host, self.jobs[key], "/r/runs/1", "/r/ws", {})

    def test_locks_live_beside_runs_so_every_run_shares_them(self) -> None:
        # A per-run lock directory would defeat the point: the limit has to
        # bind across invocations from different checkouts.
        self.assertEqual(ci.remote_root_of("/srv/ci/runs/20260101T000000-ab"), "/srv/ci")
        driver = self.driver("Static", max_jobs=4)
        self.assertIn("/r/locks/slot.", driver)
        self.assertNotIn("/r/runs/1/locks", driver)

    def test_takes_one_of_max_jobs_slots(self) -> None:
        driver = self.driver("Static", max_jobs=4)
        self.assertIn("seq 1 4", driver)
        self.assertIn("flock -n", driver)

    def test_announces_a_wait_only_when_one_happens(self) -> None:
        # An unconditional "waiting" line reads as contention in every log.
        driver = self.driver("Static", max_jobs=4)
        self.assertIn("try_slot ||", driver)
        waiting = driver.index("slots busy; waiting")
        self.assertLess(driver.index("try_slot ||"), waiting)

    def test_exclusive_lock_is_attempted_before_announcing(self) -> None:
        driver = self.driver("Static", exclusive_jobs=["Static"])
        self.assertIn('if ! flock -n "$excl_fd"', driver)

    def test_no_admission_control_when_unset(self) -> None:
        driver = self.driver("Static")
        self.assertNotIn("slot.", driver)
        self.assertNotIn("exclusive", driver)

    def test_exclusive_job_takes_a_blocking_named_lock(self) -> None:
        driver = self.driver("Static", exclusive_jobs=["Static"])
        self.assertIn("/r/locks/exclusive", driver)
        # Blocking, not -n: it must wait rather than fail.
        self.assertIn('flock "$excl_fd"', driver)

    def test_non_exclusive_job_is_unaffected(self) -> None:
        driver = self.driver("Unit", exclusive_jobs=["Static"])
        self.assertNotIn("exclusive", driver)

    def test_slot_is_released_by_process_exit(self) -> None:
        # Held via an open fd, so a killed job cannot leave a stale lock.
        driver = self.driver("Static", max_jobs=2)
        self.assertRegex(driver, r"exec \{slot_fd\}>")
        self.assertNotIn("rm -f /r/locks", driver)

    def test_admission_runs_before_the_expensive_tree_copy(self) -> None:
        driver = self.driver("Static", max_jobs=2, isolate_jobs=True)
        self.assertLess(driver.index("flock -n"), driver.index("cp -a"))


class TimeoutTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        body = textwrap.dedent(
            """
            jobs:
              Quick:
                timeout-minutes: 7
                steps:
                - run: make test
              Unbounded:
                steps:
                - run: make test
            """
        ).lstrip()
        self.jobs = {
            job.key: job
            for job in ci.parse_workflow(write_workflow(self.root, body, "t.yaml"))
        }

    def test_reads_timeout_minutes_from_the_workflow(self) -> None:
        self.assertEqual(self.jobs["Quick"].timeout_minutes, 7)
        self.assertIsNone(self.jobs["Unbounded"].timeout_minutes)

    def test_applies_the_job_budget_in_seconds(self) -> None:
        host = ci.Host(name="b", ssh="b")
        driver = ci.render_job_driver(host, self.jobs["Quick"], "/r/runs/1", "/r/ws", {})
        self.assertIn("JOB_TIMEOUT=420", driver)
        self.assertIn("timeout --kill-after=30s", driver)

    def test_falls_back_to_the_host_default(self) -> None:
        host = ci.Host(name="b", ssh="b", default_timeout_minutes=5)
        driver = ci.render_job_driver(host, self.jobs["Unbounded"], "/r/runs/1", "/r/ws", {})
        self.assertIn("JOB_TIMEOUT=300", driver)

    def test_a_step_gets_only_the_time_left_in_the_job(self) -> None:
        host = ci.Host(name="b", ssh="b")
        driver = ci.render_job_driver(host, self.jobs["Quick"], "/r/runs/1", "/r/ws", {})
        # Budget is computed per step from elapsed job time, not restarted.
        self.assertIn("JOB_TIMEOUT - ($(date +%s) - JOB_START)", driver)


class StatusJsonTest(unittest.TestCase):
    """The machine-readable contract agents branch on."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.bin = Path(self.temporary.name) / "bin"
        self.bin.mkdir()
        self.original_path = os.environ["PATH"]
        os.environ["PATH"] = f"{self.bin}{os.pathsep}{self.original_path}"
        self.addCleanup(lambda: os.environ.__setitem__("PATH", self.original_path))

    def payload(self, stdout: str, jobs=("Unit", "Race"), advisory=()):
        script = self.bin / "ssh"
        script.write_text(
            "#!/bin/sh\ncat <<'EOF'\n" + stdout + "\nEOF\n", encoding="utf-8"
        )
        script.chmod(0o755)
        manifest = {
            "run_id": "r1",
            "host": "h",
            "repo": "/repo",
            "revision": "abc",
            "workflow": "w.yaml",
            "run_dir": "/r",
            "jobs": list(jobs),
            "advisory": list(advisory),
            "coverage": {"skipped_uses": 4, "unsupported": []},
        }
        return ci.status_json(ci.Host(name="h", ssh="h"), manifest)

    def test_queued_job_is_unfinished_not_passed(self) -> None:
        # Same defect class as the summary reducer: QUEUE must not read green.
        payload, code = self.payload("N 100\nQ Unit 10\nQ Race 10\nR Unit 0 10 40")
        self.assertEqual(payload["verdict"], "unfinished")
        self.assertEqual(code, 3)
        self.assertFalse(payload["finished"])

    def test_all_job_results_wait_for_service_cleanup(self) -> None:
        payload, code = self.payload(
            "N 100\nQ Unit 0\nS Unit 0\nR Unit 0 0 30\n"
            "Q Race 0\nS Race 0\nR Race 0 0 30"
        )
        self.assertEqual(payload["verdict"], "unfinished")
        self.assertEqual(code, 3)
        self.assertFalse(payload["finished"])

    def test_separates_queue_time_from_work_time(self) -> None:
        payload, _ = self.payload(
            "N 100\nQ Unit 10\nS Unit 40\nR Unit 0 40 70\nQ Race 10\nS Race 40"
        )
        unit = next(j for j in payload["jobs"] if j["job"] == "Unit")
        self.assertEqual(unit["queue_seconds"], 30)
        self.assertEqual(unit["work_seconds"], 30)

    def test_reports_failure_and_returncode(self) -> None:
        payload, code = self.payload(
            "N 100\nQ Unit 0\nS Unit 0\nR Unit 2 0 30\n"
            "Q Race 0\nS Race 0\nR Race 0 0 30\nF 30"
        )
        self.assertEqual(payload["verdict"], "failed")
        self.assertEqual(code, 1)
        unit = next(j for j in payload["jobs"] if j["job"] == "Unit")
        self.assertEqual(unit["returncode"], 2)

    def test_advisory_failure_does_not_fail_the_run(self) -> None:
        payload, code = self.payload(
            "N 100\nQ Unit 0\nS Unit 0\nR Unit 1 0 30\n"
            "Q Race 0\nS Race 0\nR Race 0 0 30\nF 30",
            advisory=("Unit",),
        )
        self.assertEqual(payload["verdict"], "passed")
        self.assertEqual(code, 0)
        self.assertTrue(next(j for j in payload["jobs"] if j["job"] == "Unit")["advisory"])

    def test_carries_coverage_so_a_green_is_not_read_as_total(self) -> None:
        payload, _ = self.payload(
            "N 100\nQ Unit 0\nS Unit 0\nR Unit 0 0 30\n"
            "Q Race 0\nS Race 0\nR Race 0 0 30\nF 30"
        )
        self.assertEqual(payload["coverage"]["skipped_uses"], 4)


class ScratchResolutionTest(unittest.TestCase):
    """Where scratch really lands, not where `env` claims."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.bin = Path(self.temporary.name) / "bin"
        self.bin.mkdir()
        # A stub ssh that runs the probe locally, so what is under test is the
        # shell layering the real host would apply. It clears TMPDIR first: a
        # host that declares nothing must not inherit this process's TMPDIR,
        # or the fallback case would measure the workstation's environment.
        script = self.bin / "ssh"
        script.write_text("#!/bin/sh\nexec env -u TMPDIR bash\n", encoding="utf-8")
        script.chmod(0o755)
        self.original_path = os.environ["PATH"]
        os.environ["PATH"] = f"{self.bin}{os.pathsep}{self.original_path}"
        self.addCleanup(lambda: os.environ.__setitem__("PATH", self.original_path))

    def test_prelude_wins_over_env(self) -> None:
        # The regression: a prelude redirecting TMPDIR was ignored, so the
        # check measured a /tmp the host never writes to.
        host = ci.Host(
            name="h",
            ssh="h",
            env={"TMPDIR": "/declared"},
            prelude='export TMPDIR="$JOB_DIR/tmp"',
        )
        self.assertEqual(ci.effective_scratch(host, "/srv/ci"), "/srv/ci/.preflight/tmp")

    def test_env_is_used_when_the_prelude_sets_nothing(self) -> None:
        host = ci.Host(name="h", ssh="h", env={"TMPDIR": "/declared"})
        self.assertEqual(ci.effective_scratch(host, "/srv/ci"), "/declared")

    def test_falls_back_to_tmp_when_nothing_configures_it(self) -> None:
        host = ci.Host(name="h", ssh="h")
        self.assertEqual(ci.effective_scratch(host, "/srv/ci"), "/tmp")


class VerdictTest(unittest.TestCase):
    """A run in flight must never be summarised as a pass."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.bin = Path(self.temporary.name) / "bin"
        self.bin.mkdir()
        self.original_path = os.environ["PATH"]
        os.environ["PATH"] = f"{self.bin}{os.pathsep}{self.original_path}"
        self.addCleanup(lambda: os.environ.__setitem__("PATH", self.original_path))

    def stub_ssh(self, payload: str) -> None:
        script = self.bin / "ssh"
        script.write_text(
            "#!/bin/sh\ncat <<'EOF'\n" + payload + "\nEOF\n", encoding="utf-8"
        )
        script.chmod(0o755)

    def summarise(self, payload: str) -> tuple[int, str]:
        self.stub_ssh(payload)
        manifest = {
            "run_id": "r1",
            "host": "h",
            "repo": "/repo",
            "revision": "abc",
            "run_dir": "/r",
            "jobs": ["Unit", "Race"],
            "advisory": [],
        }
        import contextlib
        import io

        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = ci.summarise(ci.Host(name="h", ssh="h"), manifest, tail=0)
        return code, buffer.getvalue()

    def test_a_queued_job_alongside_passing_ones_is_not_a_pass(self) -> None:
        # Regression: QUEUE was absent from the reducer's non-terminal set, so
        # a run with every other job green reported "all jobs passed" and
        # exited 0 while a job was still waiting on a lock -- a false green
        # that contradicted the per-job states printed directly above it.
        code, output = self.summarise("N 1000\nQ Unit 900\nQ Race 900\nR Unit 0 900 950")
        self.assertEqual(code, 3, "a queued job means the run is not finished")
        self.assertIn("NOT FINISHED", output)
        self.assertNotIn("all jobs passed", output)
        self.assertIn("Race", output)

    def test_no_reducer_enumerates_in_flight_states(self) -> None:
        # The false green came from listing in-flight states instead of
        # deriving them; every verdict path must use the terminal set so a
        # future state cannot silently drop out again.
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertNotIn('("RUN", "PEND")', source)
        self.assertGreaterEqual(source.count("not in TERMINAL_STATES"), 3)

    def test_mid_run_is_not_reported_as_success(self) -> None:
        # Unit passed, Race still going: the old code said "all jobs passed".
        code, output = self.summarise("N 100\nS Unit 10\nR Unit 0 10 40\nS Race 20")
        self.assertEqual(code, 3)
        self.assertIn("NOT FINISHED", output)
        self.assertNotIn("all jobs passed", output)
        self.assertIn("Race", output)

    def test_completed_and_green_is_a_pass(self) -> None:
        code, output = self.summarise(
            "N 100\nS Unit 10\nR Unit 0 10 40\nS Race 10\nR Race 0 10 50\nF 50"
        )
        self.assertEqual(code, 0)
        self.assertIn("all jobs passed", output)

    def test_all_job_results_wait_for_service_cleanup(self) -> None:
        code, output = self.summarise(
            "N 100\nS Unit 10\nR Unit 0 10 40\nS Race 10\nR Race 0 10 50"
        )
        self.assertEqual(code, 3)
        self.assertIn("service cleanup is still running", output)
        self.assertNotIn("all jobs passed", output)

    def test_wait_does_not_return_before_service_cleanup(self) -> None:
        manifest = {
            "run_id": "r1",
            "host": "h",
            "repo": "/repo",
            "revision": "abc",
            "run_dir": "/r",
            "jobs": ["Unit"],
            "advisory": [],
        }
        before_cleanup = {
            "now": 50,
            "queued": {"Unit": 10},
            "started": {"Unit": 10},
            "results": {"Unit": {"rc": 0, "start": 10, "end": 40}},
            "finished": None,
        }
        after_cleanup = {**before_cleanup, "finished": 50}
        args = mock.Mock(fail_fast=False, interval=0, tail=0)
        with (
            mock.patch.object(
                ci,
                "fetch_status",
                side_effect=[before_cleanup, after_cleanup, after_cleanup],
            ) as fetch,
            mock.patch.object(ci.time, "sleep"),
        ):
            code = ci.follow_run(ci.Host(name="h", ssh="h"), manifest, args)

        self.assertEqual(code, 0)
        self.assertEqual(fetch.call_count, 3)

    def test_a_failure_outranks_an_unfinished_job(self) -> None:
        code, output = self.summarise("N 100\nS Unit 10\nR Unit 1 10 40\nS Race 20")
        self.assertEqual(code, 1)
        self.assertIn("failed", output)


class OverrideFlagTest(unittest.TestCase):
    """Low-disk and workspace-seizure overrides must stay separate."""

    def parse(self, *argv: str):
        return ci.build_parser().parse_args(["run", *argv])

    def test_force_does_not_imply_taking_a_live_workspace(self) -> None:
        args = self.parse("--force")
        self.assertTrue(args.force)
        self.assertFalse(args.take_workspace)

    def test_take_workspace_does_not_imply_ignoring_disk(self) -> None:
        args = self.parse("--take-workspace")
        self.assertTrue(args.take_workspace)
        self.assertFalse(args.force)


class WorkspaceKeyTest(unittest.TestCase):
    def test_is_stable_and_distinguishes_worktrees(self) -> None:
        first = ci.workspace_key(Path("/home/a/Projects/repo"))
        again = ci.workspace_key(Path("/home/a/Projects/repo"))
        other = ci.workspace_key(Path("/home/a/worktrees/repo"))
        self.assertEqual(first, again)
        self.assertNotEqual(first, other)
        self.assertTrue(first.startswith("repo-"))


class UploadTest(unittest.TestCase):
    """upload_tree writes remote files through a single ssh heredoc stream."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        # A stub ssh that executes the payload locally is the closest honest
        # analogue of the remote shell: it proves the generated stream is valid.
        # ci-remote feeds the script on stdin (see ssh_run), so exec a shell.
        script = self.bin / "ssh"
        script.write_text("#!/bin/sh\nexec bash\n", encoding="utf-8")
        script.chmod(0o755)
        self.original_path = os.environ["PATH"]
        os.environ["PATH"] = f"{self.bin}{os.pathsep}{self.original_path}"
        self.addCleanup(lambda: os.environ.__setitem__("PATH", self.original_path))

    def test_writes_every_file_and_marks_it_executable(self) -> None:
        target = self.root / "remote" / "runs" / "1"
        files = {
            f"{target}/J/run.sh": "#!/bin/sh\necho hello\n",
            f"{target}/J/step-01.sh": "make lint\n",
            f"{target}/dispatch.sh": "#!/bin/sh\ntrue\n",
        }
        ci.upload_tree(ci.Host(name="h", ssh="h"), files)
        for path, content in files.items():
            written = Path(path)
            self.assertTrue(written.exists(), path)
            self.assertEqual(written.read_text(encoding="utf-8"), content)
            self.assertTrue(os.access(written, os.X_OK), path)

    def test_records_unit_identity_as_data_before_launch(self) -> None:
        target = self.root / "remote" / "runs" / "1"
        unit_path = target / "dispatch.unit"
        unit = ci.dispatch_unit(str(target))
        ci.upload_tree(
            ci.Host(name="h", ssh="h"),
            {f"{target}/dispatch.sh": "#!/bin/sh\ntrue\n"},
            {
                str(unit_path): unit + "\n",
                f"{target}/lifecycle.v2": "",
                f"{target}/prepared": "",
            },
        )

        self.assertEqual(unit_path.read_text(encoding="utf-8"), unit + "\n")
        self.assertFalse(os.access(unit_path, os.X_OK))
        self.assertTrue((target / "lifecycle.v2").exists())
        self.assertTrue((target / "prepared").exists())

    def test_preserves_shell_metacharacters_in_step_bodies(self) -> None:
        target = self.root / "remote"
        body = "make test-integration COMPONENT=restore-courier FOCUS='a b' $HOME `id` \"q\"\n"
        ci.upload_tree(ci.Host(name="h", ssh="h"), {f"{target}/step-01.sh": body})
        self.assertEqual(
            Path(f"{target}/step-01.sh").read_text(encoding="utf-8"), body
        )


class ManifestTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        os.environ["XDG_STATE_HOME"] = self.temporary.name
        self.addCleanup(os.environ.pop, "XDG_STATE_HOME", None)

    def test_round_trips_and_remembers_the_last_run(self) -> None:
        manifest = {"run_id": "20260804T090000-ab12", "host": "big", "jobs": ["Unit"]}
        ci.save_manifest(manifest)
        self.assertEqual(ci.load_manifest("20260804T090000-ab12"), manifest)
        self.assertEqual(ci.load_manifest(None), manifest)

    def test_unknown_run_is_a_clear_error(self) -> None:
        with self.assertRaises(ci.Error) as caught:
            ci.load_manifest("nope")
        self.assertIn("unknown run", str(caught.exception))


class DurationTest(unittest.TestCase):
    def test_formats_seconds_and_minutes(self) -> None:
        self.assertEqual(ci.duration(0), "0s")
        self.assertEqual(ci.duration(59), "59s")
        self.assertEqual(ci.duration(60), "1m00s")
        self.assertEqual(ci.duration(605), "10m05s")
        self.assertEqual(ci.duration(None), "-")


GATED_WORKFLOW = textwrap.dedent(
    """
    name: Pull Request
    on:
      pull_request:
    jobs:
      changes:
        runs-on: ubuntu-latest
        outputs:
          code: ${{ steps.filter.outputs.code }}
          docs: ${{ steps.filter.outputs.docs }}
        steps:
        - uses: actions/checkout@v5
        - uses: dorny/paths-filter@v4
          id: filter
          with:
            filters: .github/ci-filters.yaml
      Lint:
        runs-on: ubuntu-latest
        steps:
        - run: make lint
      Unit:
        needs: changes
        if: needs.changes.outputs.code == 'true'
        runs-on: ubuntu-latest
        steps:
        - run: make test-unit
      Integration:
        needs: changes
        if: needs.changes.outputs.code == 'true' || needs.changes.outputs.docs == 'true'
        runs-on: ubuntu-latest
        steps:
        - run: make test-integration
      Docs:
        needs: changes
        if: ${{ needs.changes.outputs.docs == 'true' }}
        runs-on: ubuntu-latest
        steps:
        - run: make docs
      Publish:
        if: false
        runs-on: ubuntu-latest
        steps:
        - run: make publish
      Bench:
        if: needs.lint.outputs.ready == 'true'
        runs-on: ubuntu-latest
        steps:
        - run: make bench
      Audit:
        if: needs.changes.outputs.code == 'true'
        runs-on: ubuntu-latest
        steps:
        - run: make audit
    """
).lstrip()


class GlobTest(unittest.TestCase):
    """The filter globs must match what paths-filter's picomatch matches."""

    def assertMatch(self, pattern: str, path: str, want: bool) -> None:
        rule = ci.compile_rule(pattern)
        self.assertEqual(
            rule.matches(path),
            want,
            f"{pattern!r} {'should match' if want else 'should not match'} {path!r}"
            f" (regex {rule.regex.pattern})",
        )

    def test_star_stays_inside_a_segment(self) -> None:
        self.assertMatch("*.go", "main.go", True)
        self.assertMatch("*.go", "src/main.go", False)
        self.assertMatch("src/*", "src/main.go", True)
        self.assertMatch("src/*", "src/sub/main.go", False)

    def test_double_star_as_a_whole_segment_spans_segments(self) -> None:
        self.assertMatch("**", "anything/at/all", True)
        self.assertMatch("**", ".github/workflows/ci.yaml", True)
        self.assertMatch("**/*.go", "main.go", True)
        self.assertMatch("**/*.go", "a/b/c.go", True)
        # Zero segments included: src/** matches src itself, a/**/b matches a/b.
        self.assertMatch("src/**", "src", True)
        self.assertMatch("src/**", "src/deep/nested/file.go", True)
        self.assertMatch("src/**", "srcx/file.go", False)
        self.assertMatch("a/**/b", "a/b", True)
        self.assertMatch("a/**/b", "a/x/y/b", True)
        self.assertMatch("a/**/b", "a/xb", False)
        # Consecutive /**/ collapse.
        self.assertMatch("a/**/**/b", "a/b", True)

    def test_double_star_inside_a_segment_is_refused(self) -> None:
        # picomatch's reading of a `**` inside a segment depends on the rest
        # of the pattern: `**.go` matches at any depth, `**.g?o` does not.
        # Guessing either way could skip jobs GitHub runs, so it is refused.
        for pattern in ("**.go", "src**", "a**b", "**/a**b"):
            with self.assertRaises(ci.Error) as caught:
                ci.compile_rule(pattern)
            self.assertIn("** as its own segment", str(caught.exception))

    def test_question_and_character_classes(self) -> None:
        self.assertMatch("a?c", "abc", True)
        self.assertMatch("a?c", "a/c", False)
        self.assertMatch("[a-c]x", "bx", True)
        self.assertMatch("[a-c]x", "dx", False)
        self.assertMatch("[^ab]x", "cx", True)
        self.assertMatch("[^ab]x", "ax", False)

    def test_dotfiles_are_matched(self) -> None:
        # picomatch runs with dot: true, so a dot never hides a file.
        self.assertMatch(".github/**", ".github/workflows/ci.yaml", True)
        self.assertMatch("**/*.yaml", ".github/ci-filters.yaml", True)

    def test_a_leading_dot_slash_is_ignored(self) -> None:
        self.assertMatch("./src/**", "src/main.go", True)

    def test_negation_inverts_only_its_own_rule(self) -> None:
        self.assertMatch("!**/*.md", "src/main.go", True)
        self.assertMatch("!**/*.md", "README.md", False)
        self.assertMatch("!!src/**", "src/main.go", True)

    def test_braces_and_extglobs_are_refused(self) -> None:
        for pattern in ("src/{go,md}", "src/**/*+(build|test)"):
            with self.assertRaises(ci.Error) as caught:
                ci.compile_rule(pattern)
            self.assertIn("does not support", str(caught.exception))

    def test_posix_classes_are_refused_not_mistranslated(self) -> None:
        # picomatch reads `[[:digit:]]` as a class; treating the inner `[` as
        # a literal member would match `d].txt` instead of `1.txt`, silently
        # skipping a job GitHub runs. Refusing is the safe direction.
        for pattern in ("[[:digit:]].txt", "src/[[:upper:]]*", "src/[[:alpha:]0-9]*"):
            with self.assertRaises(ci.Error) as caught:
                ci.compile_rule(pattern)
            self.assertIn("POSIX character class", str(caught.exception))

    def test_a_bracket_needing_no_posix_class_still_compiles(self) -> None:
        # `[` with no `[:` inside is an ordinary class, and a bare `[:` with no
        # outer class is not a class picomatch expands.
        self.assertMatch("src/[a-c]x", "src/bx", True)
        self.assertMatch("src/[:x", "src/[:x", True)

    def test_an_invalid_range_is_a_clean_refusal(self) -> None:
        # re.error would otherwise escape main() as a traceback.
        with self.assertRaises(ci.Error) as caught:
            ci.compile_rule("src/[z-a]x")
        self.assertIn("is not valid", str(caught.exception))


class FilterEvaluationTest(unittest.TestCase):
    """A filter fires when any rule matches any changed file."""

    def evaluate(self, rules, changed):
        filters = ci.parse_filters({"code": rules}, "filters.yaml")
        return ci.evaluate_filters(filters, changed)["code"]

    def test_matches_across_rules(self) -> None:
        self.assertEqual(
            self.evaluate(["src/**", "go.mod"], ["src/main.go", "chart/x.yaml"]),
            ["src/main.go"],
        )

    def test_a_negated_rule_does_not_veto_another_rules_match(self) -> None:
        # paths-filter's default 'some' quantifier: a filter fires when any
        # rule matches, so a negated rule cannot exclude what another matched.
        self.assertEqual(
            self.evaluate(["src/**", "!**/*_test.go"], ["src/main_test.go"]),
            ["src/main_test.go"],
        )

    def test_nested_lists_are_flattened(self) -> None:
        self.assertEqual(
            self.evaluate([["a/**"], "b/**"], ["a/one", "b/two", "c/three"]),
            ["a/one", "b/two"],
        )

    def test_change_type_rules_are_refused(self) -> None:
        with self.assertRaises(ci.Error) as caught:
            ci.parse_filters({"code": {"added": "src/**"}}, "filters.yaml")
        self.assertIn("change-type", str(caught.exception))

    def test_shapeless_filters_are_refused(self) -> None:
        for document in (["code"], {"code": 3}, {}, None):
            with self.assertRaises(ci.Error):
                ci.parse_filters(document, "filters.yaml")


class ChangedGateTest(unittest.TestCase):
    """Which jobs a filters decision runs, and the reason for each."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.workflow = write_workflow(self.root, GATED_WORKFLOW)

    def decide(self, matched: dict[str, list[str]]) -> dict[str, tuple[bool, str]]:
        jobs = ci.parse_workflow(self.workflow)
        decisions = ci.decide_changed_jobs(
            jobs,
            ci.changes_job_keys(jobs),
            ci.parse_filters({"code": ["src/**"], "docs": ["**/*.md"]}, "filters.yaml"),
            matched,
            "filters.yaml",
        )
        return {d.job.key: (d.run, d.reason) for d in decisions}

    def test_a_gate_runs_only_when_a_filter_it_names_fired(self) -> None:
        outcome = self.decide({"code": ["src/main.go"], "docs": []})
        self.assertEqual(outcome["Unit"], (True, "filters code matched"))
        self.assertEqual(outcome["Integration"], (True, "filters code matched"))
        self.assertFalse(outcome["Docs"][0])
        self.assertIn("matched no changed file", outcome["Docs"][1])

    def test_an_or_joined_gate_fires_on_any_of_its_filters(self) -> None:
        outcome = self.decide({"code": [], "docs": ["README.md"]})
        self.assertEqual(
            outcome["Integration"], (True, "filters docs matched")
        )
        self.assertFalse(outcome["Unit"][0])

    def test_a_job_with_no_gate_always_runs(self) -> None:
        outcome = self.decide({"code": [], "docs": []})
        self.assertEqual(outcome["Lint"], (True, "no `if:`; always runs"))

    def test_a_non_path_if_runs_the_job(self) -> None:
        outcome = self.decide({"code": [], "docs": []})
        self.assertEqual(
            outcome["Bench"],
            (
                True,
                "if: gates on needs.lint.outputs.ready, not this workflow's "
                "changes job; always runs",
            ),
        )

    def test_a_gate_on_the_changes_job_the_job_does_not_need_runs(self) -> None:
        outcome = self.decide({"code": ["src/main.go"], "docs": []})
        self.assertEqual(
            outcome["Audit"],
            (
                True,
                "if: gates on needs.changes.outputs.code, the job does not "
                "need changes; always runs",
            ),
        )

    def test_if_false_never_runs(self) -> None:
        outcome = self.decide({"code": ["src/main.go"], "docs": []})
        self.assertEqual(outcome["Publish"], (False, "`if: false`"))

    def test_the_changes_job_itself_is_never_run(self) -> None:
        outcome = self.decide({"code": ["src/main.go"], "docs": []})
        self.assertFalse(outcome["changes"][0])
        self.assertIn("no runnable steps", outcome["changes"][1])

    def test_a_gate_on_an_undeclared_filter_is_an_error(self) -> None:
        jobs = ci.parse_workflow(self.workflow)
        filters = ci.parse_filters({"code": ["src/**"]}, "filters.yaml")
        with self.assertRaises(ci.Error) as caught:
            ci.decide_changed_jobs(
                jobs, ci.changes_job_keys(jobs), filters, {"code": []}, "filters.yaml"
            )
        self.assertIn("docs", str(caught.exception))
        self.assertIn("filters.yaml defines", str(caught.exception))

    def test_no_changes_job_means_no_gate_is_evaluated(self) -> None:
        workflow = write_workflow(
            self.root,
            textwrap.dedent(
                """
                jobs:
                  Unit:
                    if: needs.changes.outputs.code == 'true'
                    steps:
                    - run: make test-unit
                """
            ).lstrip(),
            name="ungated.yaml",
        )
        jobs = ci.parse_workflow(workflow)
        self.assertEqual(ci.changes_job_keys(jobs), set())
        decisions = ci.decide_changed_jobs(
            jobs, set(), {"code": ["src/**"]}, {"code": []}, "filters.yaml"
        )
        self.assertEqual(decisions[0].run, True)


class ChangedFilesTest(unittest.TestCase):
    """What counts as changed: the merge base, the worktree, untracked files."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.git("init", "-q", "-b", "main")
        self.write("base.txt", "base\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")

    def git(self, *args: str) -> subprocess.CompletedProcess:
        result = subprocess.run(
            ["git", "-C", str(self.root), *args], capture_output=True, text=True
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def write(self, relative: str, content: str) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def changed(self, base: str = "main") -> list[str]:
        _, files = ci.changed_files(self.root, base)
        return files

    def test_base_is_the_merge_base_not_the_base_tip(self) -> None:
        self.git("checkout", "-qb", "topic")
        self.write("topic.txt", "topic\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "topic work")
        self.git("checkout", "-q", "main")
        self.write("main-only.txt", "main moves on\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "main moves on")
        self.git("checkout", "-q", "topic")

        self.assertEqual(self.changed(base="main"), ["topic.txt"])

    def test_uncommitted_and_untracked_files_count(self) -> None:
        # The tree is rsynced as-is, so an uncommitted edit, a staged file and
        # an untracked file all reach the box and all count.
        self.write("base.txt", "edited but not committed\n")
        self.write("staged.txt", "staged\n")
        self.git("add", "staged.txt")
        self.write("untracked.txt", "untracked\n")

        self.assertEqual(
            self.changed(), ["base.txt", "staged.txt", "untracked.txt"]
        )

    def test_renames_count_both_paths(self) -> None:
        self.git("mv", "base.txt", "moved.txt")
        self.assertEqual(self.changed(), ["base.txt", "moved.txt"])

    def test_an_unresolvable_base_is_an_error(self) -> None:
        with self.assertRaises(ci.Error) as caught:
            ci.changed_files(self.root, "origin/nonexistent")
        self.assertIn("origin/nonexistent", str(caught.exception))

    def test_no_common_ancestor_counts_every_file(self) -> None:
        self.git("checkout", "-q", "--orphan", "unrelated")
        self.git("rm", "-rq", "--cached", ".")
        self.write("other.txt", "other\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "unrelated history")

        base, files = ci.changed_files(self.root, "main")
        self.assertIn("no common ancestor", base)
        # With no common ancestor every file counts, tracked or not.
        self.assertEqual(files, ["base.txt", "other.txt"])


class SelectChangedJobsTest(unittest.TestCase):
    """--changed end to end: the filters file, the report, the selection."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.git("init", "-q", "-b", "main")
        filters = self.root / ".github" / "ci-filters.yaml"
        filters.parent.mkdir(parents=True)
        filters.write_text(
            "code:\n  - 'src/**'\ndocs:\n  - '**/*.md'\n", encoding="utf-8"
        )
        write_workflow(self.root, GATED_WORKFLOW)
        self.write("src/main.go", "x\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        self.args = mock.Mock(changed=True, filters=None, base="main")

    def git(self, *args: str) -> subprocess.CompletedProcess:
        result = subprocess.run(
            ["git", "-C", str(self.root), *args], capture_output=True, text=True
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def write(self, relative: str, content: str) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def select(self) -> tuple[list[str], frozenset[str], str]:
        import contextlib
        import io

        jobs = ci.parse_workflow(
            self.root / ".github" / "workflows" / "pull-request.yaml"
        )
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            selected, settled = ci.select_changed_jobs(self.root, jobs, self.args)
        return [job.key for job in selected], settled, buffer.getvalue()

    def test_selects_jobs_and_reports_each_fate(self) -> None:
        self.git("checkout", "-qb", "topic")
        self.write("docs/guide.md", "guide\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "docs change")

        selected, _, report = self.select()
        self.assertEqual(selected, ["Lint", "Integration", "Docs", "Bench", "Audit"])
        self.assertIn("filter docs: true (docs/guide.md)", report)
        self.assertIn("filter code: false", report)
        self.assertIn("run Lint: no `if:`; always runs", report)
        self.assertIn("skip Unit: filters code matched no changed file", report)
        self.assertIn("run Integration: filters docs matched", report)
        self.assertIn("run Docs: filters docs matched", report)
        self.assertIn("skip Publish: `if: false`", report)

    def test_uncommitted_files_drive_the_selection(self) -> None:
        self.write("src/new.go", "x\n")

        selected, _, _ = self.select()
        self.assertEqual(selected, ["Lint", "Unit", "Integration", "Bench", "Audit"])

    def test_the_filters_file_can_be_overridden(self) -> None:
        self.git("checkout", "-qb", "topic")
        self.write("docs/guide.md", "guide\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "docs change")
        # The default file would leave code false for a Markdown change; the
        # override matches everything, so Unit runs only if it was read.
        self.write(
            "custom-filters.yaml", "code:\n  - '**'\ndocs:\n  - '**/*.md'\n"
        )
        self.args.filters = "custom-filters.yaml"

        selected, _, _ = self.select()
        self.assertIn("Unit", selected)
        self.assertIn("Docs", selected)

    def test_a_missing_filters_file_is_an_error(self) -> None:
        (self.root / ".github" / "ci-filters.yaml").unlink()
        with self.assertRaises(ci.Error) as caught:
            self.select()
        self.assertIn("ci-filters.yaml", str(caught.exception))

    def test_the_changes_job_declared_filters_file_is_read(self) -> None:
        # Declared elsewhere in the workflow: evaluating the default instead
        # would under-select and skip a job GitHub runs.
        self.write(
            ".github/workflows/pull-request.yaml",
            GATED_WORKFLOW.replace(
                ".github/ci-filters.yaml", ".github/custom.yaml"
            ),
        )
        self.write(".github/custom.yaml", "code:\n  - '**/*.md'\ndocs:\n  - '**'\n")
        self.git("checkout", "-qb", "topic")
        self.write("docs/guide.md", "guide\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "docs change")

        selected, _, _ = self.select()
        self.assertIn("Unit", selected)

    def test_an_explicit_filters_flag_wins_over_the_declared_file(self) -> None:
        self.write(
            ".github/workflows/pull-request.yaml",
            GATED_WORKFLOW.replace(
                ".github/ci-filters.yaml", ".github/custom.yaml"
            ),
        )
        self.write("mine.yaml", "code:\n  - '**/*.md'\ndocs:\n  - '**/*.md'\n")
        self.args.filters = "mine.yaml"
        self.git("checkout", "-qb", "topic")
        self.write("docs/guide.md", "guide\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "docs change")
        # Under custom.yaml a Markdown change leaves code false; under mine.yaml
        # it fires. Unit runs only if the explicit flag was honoured.
        self.write(".github/custom.yaml", "code:\n  - 'src/**'\ndocs:\n  - '**/*.md'\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "custom filters")

        selected, _, _ = self.select()
        self.assertIn("Unit", selected)

    def test_inline_filters_are_refused(self) -> None:
        self.write(
            ".github/workflows/pull-request.yaml",
            GATED_WORKFLOW.replace(
                "filters: .github/ci-filters.yaml",
                "filters: |\n            src:\n              - 'src/**'",
            ),
        )
        with self.assertRaises(ci.Error) as caught:
            self.select()
        self.assertIn("inline", str(caught.exception))

    def test_a_non_default_predicate_quantifier_is_refused(self) -> None:
        # `every` selects a different set of jobs than the `some` this runner
        # evaluates, so choosing either would disagree with GitHub.
        self.write(
            ".github/workflows/pull-request.yaml",
            GATED_WORKFLOW.replace(
                "filters: .github/ci-filters.yaml",
                "filters: .github/ci-filters.yaml\n        predicate-quantifier: every",
            ),
        )
        with self.assertRaises(ci.Error) as caught:
            self.select()
        message = str(caught.exception)
        self.assertIn("predicate-quantifier", message)
        self.assertIn("every", message)

    def test_the_default_predicate_quantifier_is_evaluated(self) -> None:
        self.write(
            ".github/workflows/pull-request.yaml",
            GATED_WORKFLOW.replace(
                "filters: .github/ci-filters.yaml",
                "filters: .github/ci-filters.yaml\n        predicate-quantifier: some",
            ),
        )
        self.write("src/new.go", "x\n")
        selected, _, _ = self.select()
        self.assertIn("Unit", selected)

    def test_a_gate_this_run_settled_carries_no_not_evaluated_note(self) -> None:
        # --changed evaluated the gate, so repeating "not evaluated here"
        # would contradict the line above it.
        self.write("src/new.go", "x\n")
        selected, settled, _ = self.select()
        self.assertIn("Unit", selected)
        self.assertIn("Unit", settled)
        self.assertNotIn("Bench", settled)

        import io

        buffer = io.StringIO()
        ci.report_fidelity(
            ci.parse_workflow(
                self.root / ".github" / "workflows" / "pull-request.yaml"
            ),
            buffer,
            settled,
        )
        report = buffer.getvalue()
        self.assertNotIn("! Unit:", report)
        self.assertIn("! Bench:", report)
        self.assertIn("not evaluated here", report)

    def test_changed_with_job_is_an_error(self) -> None:
        args = mock.Mock(
            host=None,
            workflow=None,
            job=["Unit"],
            changed=True,
            filters=None,
            base=None,
            force=False,
            take_workspace=False,
            verbose=False,
            parallel=None,
            detach=False,
        )
        with self.assertRaises(ci.Error) as caught:
            ci.cmd_run(args)
        self.assertIn("--changed", str(caught.exception))
        self.assertIn("--job", str(caught.exception))


class RecordedCoverageTest(unittest.TestCase):
    """What a later `status` verdict knows, not just what launch printed."""

    WORKFLOW = textwrap.dedent(
        """
        name: Pull Request
        on:
          pull_request:
        jobs:
          changes:
            runs-on: ubuntu-latest
            outputs:
              code: ${{ steps.filter.outputs.code }}
            steps:
            - uses: actions/checkout@v5
            - uses: dorny/paths-filter@v4
              id: filter
              with:
                filters: .github/ci-filters.yaml
          Unit:
            needs: changes
            if: needs.changes.outputs.code == 'true'
            runs-on: ubuntu-latest
            steps:
            - run: make test-unit
        """
    ).lstrip()

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        os.environ["XDG_STATE_HOME"] = self.temporary.name
        self.addCleanup(os.environ.pop, "XDG_STATE_HOME", None)
        self.git("init", "-q", "-b", "main")
        filters = self.root / ".github" / "ci-filters.yaml"
        filters.parent.mkdir(parents=True)
        filters.write_text("code:\n  - 'src/**'\n", encoding="utf-8")
        write_workflow(self.root, self.WORKFLOW)
        self.write("src/main.go", "x\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")

    def git(self, *args: str) -> subprocess.CompletedProcess:
        result = subprocess.run(
            ["git", "-C", str(self.root), *args], capture_output=True, text=True
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def write(self, relative: str, content: str) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def run_manifest(self, **overrides) -> dict:
        """Drive cmd_run to the manifest write, mocking only the remote box."""
        import contextlib
        import io

        args = mock.Mock(
            host=None,
            workflow=None,
            job=[],
            changed=False,
            filters=None,
            base="main",
            force=False,
            take_workspace=False,
            verbose=False,
            parallel=None,
            detach=True,
        )
        for name, value in overrides.items():
            setattr(args, name, value)
        remote = {
            "resolve_host": ci.Host("h", "h"),
            "repo_root_of": self.root,
            "remote_root": "/srv/ci",
            "head_description": "abc",
            "active_run_for": None,
            "find_seed_workspace": None,
        }
        with contextlib.ExitStack() as stack:
            for name, value in remote.items():
                stack.enter_context(
                    mock.patch.object(ci, name, return_value=value)
                )
            for name in (
                "check_remote_service_manager",
                "check_free_space",
                "prune_remote",
                "claim_workspace",
                "sync_workspace",
                "upload_tree",
                "ssh_run",
            ):
                stack.enter_context(mock.patch.object(ci, name))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            self.assertEqual(ci.cmd_run(args), 0)
        return ci.load_manifest(None)

    def test_a_gate_the_run_did_not_settle_is_recorded(self) -> None:
        # Launch prints the caveat; a `status` read later has only the
        # manifest, and must not read a green as full coverage.
        manifest = self.run_manifest(job=["Unit"])
        self.assertIn(ci.IF_NOT_EVALUATED, manifest["coverage"]["unsupported"])

    def test_a_gate_this_run_settled_is_not_recorded(self) -> None:
        self.git("checkout", "-qb", "topic")
        self.write("src/more.go", "y\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "code change")
        manifest = self.run_manifest(changed=True)
        self.assertEqual(manifest["jobs"], ["Unit"])
        self.assertEqual(manifest["coverage"]["unsupported"], [])

    def test_a_job_gated_off_entirely_is_recorded_as_left_out(self) -> None:
        workflow = self.WORKFLOW + textwrap.indent(
            textwrap.dedent(
                """
                Deploy:
                  runs-on: ubuntu-latest
                  steps:
                  - if: vars.EXAMPLE_ID != ''
                    run: ./deploy
                """
            ),
            "  ",
        )
        write_workflow(self.root, workflow)
        manifest = self.run_manifest()
        self.assertNotIn("Deploy", manifest["jobs"])
        self.assertEqual(manifest["coverage"]["left_out"], ["Deploy"])


if __name__ == "__main__":
    unittest.main()
