"""The TypeScript backend deploys next to Python (CHB-229, ADR-8a8a).

One push to main builds both images and deploys both services through the same deployer.
The TypeScript service comes from the human's Terraform apply, so until it exists the deploy
skips it with a notice: a merge before the apply must not turn the deploy red.

The tests read the files as text: `python3 -I` has no YAML or HCL parser.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / ".github" / "workflows" / "deploy.yml"
DOCKERFILE = ROOT / "Dockerfile"
CLOUD_RUN = ROOT / "infra" / "gcp" / "cloud_run.tf"


def job_block(text: str, job: str) -> str:
    match = re.search(rf"^  {re.escape(job)}:\n((?:    .*\n|\s*\n)*)", text, re.MULTILINE)
    if not match:
        raise AssertionError(f"no job {job}")
    return match.group(1)


def resource_block(text: str, address: str) -> str:
    kind, name = address.split(".")
    match = re.search(rf'^resource "{kind}" "{name}" \{{\n(.*?)^\}}', text, re.MULTILINE | re.DOTALL)
    if not match:
        raise AssertionError(f"no resource {address}")
    return match.group(1)


class DeployWorkflowTest(unittest.TestCase):
    def setUp(self):
        text = DEPLOY.read_text()
        self.python = job_block(text, "deploy")
        self.deploy = job_block(text, "deploy-typescript")

    def test_runs_in_its_own_job_in_the_production_environment_so_python_and_smoke_never_wait_on_it(self):
        self.assertNotIn("typescript", self.python.lower())
        self.assertRegex(self.deploy, r"(?m)^    needs: gate$")
        # The deployer credential and a public service: behind the production environment, like `deploy`.
        self.assertRegex(self.deploy, r"(?m)^    environment:\n      name: production$")
        self.assertNotIn("deploy-typescript", job_block(DEPLOY.read_text(), "smoke"))

    def test_logs_docker_in_to_the_registry_before_the_push(self):
        self.assertLess(self.deploy.index("gcloud auth configure-docker"), self.deploy.index("docker push"))

    def test_builds_the_typescript_target_into_its_own_image(self):
        self.assertIn('--target typescript -t "$IMAGE_TYPESCRIPT"', self.deploy)
        self.assertRegex(DEPLOY.read_text(), r"IMAGE_TYPESCRIPT: .*/chb/app-typescript:\$\{\{ github\.event\.workflow_run\.head_sha \}\}")

    def test_skips_only_when_the_service_is_missing_and_before_any_build(self):
        step = self.deploy[self.deploy.index("Build, push and deploy the TypeScript backend") :]
        # `list` fails on errors and prints nothing for a missing service; `describe` would fail for both.
        self.assertRegex(step, r'gcloud run services list .*--filter="metadata\.name=chb-typescript"')
        self.assertNotRegex(step.split("docker build", 1)[0], r"services describe")
        skip = re.search(r'if \[ -z "\$existing" \]; then\n(.*?)\n\s*fi', step, re.DOTALL)
        assert skip is not None
        self.assertIn("::notice::", skip.group(1))
        self.assertRegex(skip.group(1), r"exit 0\s*$")
        self.assertLess(step.index("exit 0"), step.index("docker build"))
        self.assertIn('gcloud run deploy chb-typescript --image "$IMAGE_TYPESCRIPT"', step)

    def test_checks_the_typescript_version_after_its_deploy(self):
        self.assertIn('"$TYPESCRIPT_URL/api/health"', self.deploy)

    def test_the_python_deploy_is_unchanged(self):
        self.assertIn('docker build --build-arg "APP_VERSION=$APP_VERSION" -t "$IMAGE" .', self.python)
        self.assertIn('gcloud run deploy chb --image "$IMAGE"', self.python)


class DockerfileTest(unittest.TestCase):
    def test_python_stays_the_default_target(self):
        stages = re.findall(r"^FROM \S+ AS (\S+)$", DOCKERFILE.read_text(), re.MULTILINE)
        self.assertEqual(stages[-1], "runtime")
        self.assertIn("typescript", stages)

    def test_the_typescript_image_serves_the_frontend_build_as_a_non_root_user(self):
        text = DOCKERFILE.read_text()
        stage = text[text.index("AS typescript\n") : text.index("AS runtime")]
        self.assertIn("COPY --from=frontend /app/frontend/dist /app/static", stage)
        self.assertIn("STATIC_DIR=/app/static", stage)
        self.assertIn("USER node", stage)

    def test_install_scripts_stay_off(self):
        text = DOCKERFILE.read_text()
        stage = text[text.index("AS typescript-build") : text.index("AS typescript\n")]
        installs = re.findall(r"npm ci[^\n&]*", stage)
        self.assertTrue(installs)
        for install in installs:
            self.assertIn("--ignore-scripts", install)


class CloudRunTest(unittest.TestCase):
    def test_the_typescript_service_runs_one_instance(self):
        block = resource_block(CLOUD_RUN.read_text(), "google_cloud_run_v2_service.chb_typescript")
        template = block[block.index("template {") :]
        self.assertRegex(template, r"min_instance_count\s*=\s*0\s+max_instance_count\s*=\s*1\b")

    def test_the_typescript_service_uses_the_runtime_identity_and_keeps_its_image_from_deploy(self):
        block = resource_block(CLOUD_RUN.read_text(), "google_cloud_run_v2_service.chb_typescript")
        self.assertRegex(block, r"service_account\s*=\s*google_service_account\.runtime\.email")
        self.assertIn("template[0].containers[0].image", block)
        self.assertRegex(block, r"prevent_destroy\s*=\s*true")

    def test_both_services_send_telemetry_to_google_with_their_region(self):
        # CHB-261: without the endpoint the TypeScript service sends nothing; without the
        # region, telemetry.googleapis.com rejects every metric point.
        text = CLOUD_RUN.read_text()
        for service in ("google_cloud_run_v2_service.chb", "google_cloud_run_v2_service.chb_typescript"):
            with self.subTest(service=service):
                block = resource_block(text, service)
                self.assertRegex(
                    block,
                    r'name\s*=\s*"OTEL_EXPORTER_OTLP_ENDPOINT"\s+value\s*=\s*"https://telemetry\.googleapis\.com"',
                )
                self.assertRegex(block, r'name\s*=\s*"GOOGLE_CLOUD_REGION"\s+value\s*=\s*var\.region')


if __name__ == "__main__":
    unittest.main()
