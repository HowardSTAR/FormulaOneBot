"""Exercise the browser release gate offline, including failures and report validation."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from cli_fixtures import cli_environment, shell_path, write_fake_cli

HERE = Path(__file__).resolve().parent
DOCKER = '''#!/usr/bin/python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with open("calls", "a") as log:
    print(json.dumps(args), file=log)
case = os.environ["CASE"]
if "node_modules/@playwright/test/cli.js" in args:
    if case == "missing":
        sys.exit(0)
    target = Path("reports/playwright")
    target.mkdir()
    (target/"index.html").write_text("report")
    (target/"recording.webm").write_text("video")
    extra = "<skipped/>" if case == "skipped" else "<failure/>" if case == "failed" else ""
    cases = '<testcase name="[chromium] first">' + extra + '</testcase>'
    if case != "partial":
        cases += '<testcase name="[webkit] first"/>'
    if case == "empty":
        cases = ""
    Path("reports/playwright.xml").write_text("<testsuites>" + cases + "</testsuites>")
    if case == "exit":
        sys.exit(9)
if args[0] == "exec" and "ElementTree" in args[-1]:
    import subprocess
    sys.exit(subprocess.call([sys.executable, "-c", args[-1].replace("/reports/", "reports/")]))
'''


class BrowserGate(unittest.TestCase):
    def stage(self, case):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "scripts").mkdir()
            (root / "scripts/qa_web.py").touch()
            (root / "front/e2e").mkdir(parents=True)
            for name in ("playwright.config.mjs", "package-lock.json"):
                (root / "front" / name).touch()
            (root / "front/package.json").write_text('{\n  "@playwright/test": "1.65.1",\n  "other": "1"\n}')
            write_fake_cli(root / "docker", DOCKER)
            env = cli_environment(tmp, WORKSPACE=tmp, CI_SCRIPTS=tmp, BUILD_NUMBER="71",
                                  CASE=case, APP_IMAGE="candidate:71", CI_SCOPE="backend")
            run = subprocess.run([shell_path(), str(HERE / "run-ci.sh"), "playwright"],
                                 env=env, capture_output=True, timeout=20)
            if case == "ok":
                self.assertEqual(run.returncode, 0, run.stderr)
            else:
                self.assertNotEqual(run.returncode, 0)
            calls = [json.loads(row) for row in (root / "calls").read_text().splitlines()]
            self.assertEqual(calls[-1], ["rm", "-f", "--volumes", "f1hub-ci-pg-71"])
            self.assertEqual(set(calls[-2][2:]), {"f1hub-ci-pw-api-71", "f1hub-ci-pw-browser-71"})
            if case == "exit":
                self.assertEqual(run.returncode, 9)
                self.assertTrue((root / "reports/playwright/recording.webm").is_file())
            return calls

    def test_isolated_candidate_and_both_browsers_on_backend_only_build(self):
        calls = self.stage("ok")
        app = next(c for c in calls if "candidate:71" in c)
        browser = next(c for c in calls if "--project=chromium" in c)
        self.assertIn("--candidate", app)
        self.assertIn("--project=webkit", browser)
        self.assertIn("mcr.microsoft.com/playwright:v1.65.1-noble", browser)
        self.assertTrue(any("npm" in c and "ci" in c for c in calls))
        for command in [app, browser]:
            self.assertIn("container:f1hub-ci-pg-71", command)
            self.assertNotIn("-p", command)
            self.assertNotIn("docker.sock", " ".join(command))

    def test_nonzero_exit_or_incomplete_junit_stops_stage(self):
        for case in ("exit", "missing", "empty", "partial", "skipped", "failed"):
            with self.subTest(case=case):
                self.stage(case)

    @staticmethod
    def pipelines():
        yield HERE.parent / "vps/jenkins/Jenkinsfile"
        root = HERE.parents[1] / "Jenkinsfile"
        if root.exists():  # Only deploy/ is mounted in the offline CI container.
            yield root

    def test_publish_latest_report_even_on_failure_without_archiving_video_history(self):
        for pipeline in self.pipelines():
            with self.subTest(pipeline=pipeline.name):
                text = pipeline.read_text()
                stage = text.split("stage('Playwright')")[1].split("stage('Deploy verified image')")[0]
                post = stage.split("post {")[1].split("always {")[1]
                self.assertIn("if (fileExists('reports/playwright/index.html'))", post)
                publisher = post.split("publishHTML(target: [")[1].split("])")[0]
                for option in ("reportName: 'Playwright'", "reportDir: 'reports/playwright'",
                               "reportFiles: 'index.html'", "keepAll: false",
                               "alwaysLinkToLastBuild: true", "allowMissing: false"):
                    self.assertIn(option, publisher)
                archives = [line for line in text.splitlines() if "archiveArtifacts" in line]
                self.assertEqual(len(archives), 1)
                self.assertIn("artifacts: 'reports/**/*', excludes: 'reports/playwright/**'", archives[0])

    def test_pipeline_cannot_publish_without_a_successful_browser_stage(self):
        for pipeline in self.pipelines():
            text = pipeline.read_text()
            before, deploy = text.split("stage('Deploy verified image')")
            stage = before.split("stage('Playwright')")[1]
            self.assertIn('sh \'bash "$CI_SCRIPTS/run-ci.sh" playwright\'', stage)
            self.assertIn("junit allowEmptyResults: false, testResults: 'reports/playwright.xml'", stage)
            self.assertLess(stage.index('run-ci.sh'), stage.index("env.PLAYWRIGHT_OK = 'yes'"))
            self.assertIn("currentBuild.currentResult == 'SUCCESS'", deploy)
            self.assertLess(deploy.index("env.PLAYWRIGHT_OK != 'yes'"), deploy.index('run-ci.sh" publish'))
            if 'CI_SCOPE' in deploy:
                for scope in ("backend", "web", "full"):
                    self.assertIn(f"'{scope}'", stage)
