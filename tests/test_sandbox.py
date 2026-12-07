import unittest

from arena.sandbox import DEFAULT_IMAGE, PlayerSource, Sandbox, docker_run_arguments


class SandboxImageTests(unittest.TestCase):
    def test_image_is_pinned_by_digest(self):
        # A floating tag would let the interpreter change under players between
        # a local run and a CI run.
        self.assertTrue(DEFAULT_IMAGE.startswith("python:3.12-slim@sha256:"))
        self.assertEqual(len(DEFAULT_IMAGE.rsplit("@sha256:", 1)[1]), 64)


class DockerHardeningTests(unittest.TestCase):
    def setUp(self):
        self.args = docker_run_arguments("/tmp/work", "gomoku-arena-test")

    def value_of(self, flag):
        return self.args[self.args.index(flag) + 1]

    def test_network_is_disabled(self):
        self.assertEqual(self.value_of("--network"), "none")

    def test_all_capabilities_dropped(self):
        self.assertEqual(self.value_of("--cap-drop"), "ALL")

    def test_no_privilege_escalation(self):
        self.assertIn("no-new-privileges", self.args)

    def test_root_filesystem_is_read_only(self):
        self.assertIn("--read-only", self.args)
        self.assertTrue(any("/tmp:rw" in arg for arg in self.args))

    def test_runs_as_unprivileged_user(self):
        self.assertEqual(self.value_of("--user"), "65534:65534")

    def test_resource_limits_present(self):
        self.assertEqual(self.value_of("--memory"), "256m")
        self.assertEqual(self.value_of("--memory-swap"), "256m")
        self.assertEqual(self.value_of("--pids-limit"), "64")
        self.assertEqual(self.value_of("--cpus"), "1")
        self.assertEqual(self.value_of("--ulimit"), "nofile=256:256")

    def test_an_init_reaps_orphans(self):
        self.assertIn("--init", self.args)

    def test_player_is_mounted_read_only(self):
        self.assertIn("/tmp/work:/player:ro", self.args)


class SandboxReleaseTests(unittest.TestCase):
    def test_release_stops_the_process_before_the_next_game(self):
        with Sandbox(mode="local") as sandbox:
            proc = sandbox.spawn(PlayerSource("sleeper", "import time\ntime.sleep(60)\n"))
            sandbox.release(proc)
            self.assertIsNotNone(proc.poll(), "release must not leave the player running")


if __name__ == "__main__":
    unittest.main()
