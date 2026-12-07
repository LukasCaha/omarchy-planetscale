import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

import fetch


def ready_database(**extra):
    database = {
        "name": "app",
        "state": "ready",
        "ready": True,
        "html_url": "https://app.planetscale.com/acme/app",
        "resizing": False,
        "resize_queued": False,
        "config_changing": False,
        "config_change_queued": False,
        "open_schema_recommendations_count": 0,
    }
    database.update(extra)
    return database


def deploys(items, **extra):
    data = {"data": items}
    data.update(extra)
    return {"ok": True, "status": 200, "data": data}


def metrics(series):
    return {
        "ok": True,
        "status": 200,
        "data": {"metrics": [{"metric": name, "values": values} for name, values in series]},
    }


def insights(rows):
    return {"ok": True, "status": 200, "data": {"data": rows}}


def empty_metrics():
    return metrics([])


def empty_insights():
    return insights([])


class PresenceTests(unittest.TestCase):
    def test_ready_database(self):
        payload = fetch.compose(
            ready_database(),
            deploys([]),
            metrics([
                ("planetscale_pods_cpu_util_percentages", [{"role": "primary", "value": 4}, {"role": "replica", "value": 80}]),
                ("planetscale_pods_mem_util_percentages", [{"role": "primary", "value": 31}]),
                ("planetscale_volume_usage_percentage", [{"role": "primary", "value": 22}]),
                ("connections", [{"value": 12}]),
                ("planetscale_replica_lag_seconds", [{"role": "replica", "value": 0.4}]),
            ]),
            empty_insights(),
            "acme",
            "main",
        )
        self.assertEqual(payload["tone"], "ok")
        self.assertEqual(payload["error"], None)
        self.assertIn("State: ready", payload["tooltip"])
        self.assertIn("No resize or config change", payload["tooltip"])
        self.assertIn("Schema recommendations: 0", payload["tooltip"])
        self.assertIn("None open", payload["tooltip"])
        self.assertIn("Connections: 12", payload["tooltip"])
        self.assertIn("CPU: 4%", payload["tooltip"])
        self.assertNotIn("80%", payload["tooltip"])
        self.assertIn("Replica lag: 0.4s", payload["tooltip"])
        self.assertIn("Query errors: none", payload["tooltip"])
        self.assertEqual(payload["url"], "https://app.planetscale.com/acme/app")

    def test_deploy_in_progress(self):
        payload = fetch.compose(
            ready_database(),
            deploys([{
                "number": 12,
                "branch": "feature",
                "into_branch": "main",
                "state": "open",
                "deployment_state": "in_progress",
            }]),
            empty_metrics(),
            empty_insights(),
            "acme",
            "main",
        )
        self.assertEqual(payload["tone"], "warn")
        self.assertIn("#12 feature → main · in progress", payload["tooltip"])

    def test_deploy_requests_missing_on_postgres(self):
        payload = fetch.compose(
            ready_database(),
            {"ok": False, "status": 404, "unsupported": True, "body": "not found"},
            empty_metrics(),
            empty_insights(),
            "acme",
            "main",
        )
        self.assertEqual(payload["tone"], "ok")
        self.assertIn("Schema deploys are not available for this database", payload["tooltip"])
        self.assertIn("Query errors: none", payload["tooltip"])

    def test_vitess_tablet_metrics(self):
        payload = fetch.compose(
            ready_database(),
            deploys([]),
            {
                "ok": True,
                "status": 200,
                "data": {
                    "metrics": [
                        {"metric": "primary_cpu_usage", "values": [{"value": 36}]},
                        {"metric": "primary_memory_usage", "values": [{"value": 67}]},
                        {"metric": "replication_lag", "values": [{"value": 0}, {"value": 1.2}]},
                    ],
                    "disk_used_bytes": 16,
                    "disk_free_bytes": 54757998592,
                },
            },
            empty_insights(),
            "acme",
            "main",
        )
        self.assertIn("CPU: 36%", payload["tooltip"])
        self.assertIn("Memory: 67%", payload["tooltip"])
        self.assertIn("Replica lag: 1.2s", payload["tooltip"])
        self.assertIn("Disk: 16 B used, 51 GiB free", payload["tooltip"])
        pins = {row["id"]: row["pin"] for row in payload["numbers"]}
        self.assertEqual(pins["cpu"], "cpu 36%")
        self.assertEqual(pins["lag"], "lag 1.2s")
        self.assertEqual(pins["disk"], "disk 16 B/51 GiB")

    def test_partial_metrics(self):
        payload = fetch.compose(
            ready_database(),
            deploys([]),
            metrics([("connections", [{"value": 3}])]),
            empty_insights(),
            "acme",
            "main",
        )
        self.assertIn("Connections: 3", payload["tooltip"])
        self.assertIn("CPU: unavailable", payload["tooltip"])
        self.assertIn("Memory: unavailable", payload["tooltip"])
        self.assertIn("Disk: unavailable", payload["tooltip"])
        self.assertIn("Replica lag: unavailable", payload["tooltip"])

    def test_query_error_fingerprint(self):
        sql = "select " + ("very_long_column_" * 8) + " from users where id = ?"
        payload = fetch.compose(
            ready_database(),
            deploys([]),
            empty_metrics(),
            insights([
                {"error_count": 0, "normalized_sql": "select 1"},
                {"error_count": 4, "normalized_sql": sql},
                {"error_count": 1, "normalized_sql": "select 2"},
            ]),
            "acme",
            "main",
        )
        self.assertEqual(payload["insightRows"], [])
        self.assertIn("Query errors: 2 fingerprints", payload["tooltip"])
        self.assertIn("4 errors · ", payload["tooltip"])
        self.assertIn("…", payload["tooltip"])
        self.assertLess(len(payload["tooltip"].split("4 errors · ", 1)[1]), 90)

    def test_collective_latency_and_query_rate(self):
        now = 1_000_000
        original = fetch.time.time
        fetch.time.time = lambda: now
        try:
            payload = fetch.compose(
                ready_database(),
                deploys([]),
                empty_metrics(),
                empty_insights(),
                "acme",
                "main",
                {
                    "ok": True,
                    "status": 200,
                    "data": {
                        "interval": 60,
                        "series": [
                            {"metric": "latency_p50", "points": [[now - 120, 1.06], [now - 10, 9]]},
                            {"metric": "latency_p95", "points": [[now - 120, 1.69], [now - 10, 9]]},
                            {"metric": "latency_p99", "points": [[now - 120, 2.78], [now - 10, 50]]},
                            {"metric": "latency_p999", "points": [[now - 120, 3.98], [now - 10, 80]]},
                            {"metric": "latency_max", "points": [[now - 120, 3.98], [now - 10, 80]]},
                            {"metric": "queries", "points": [[now - 120, 120], [now - 10, 9999]]},
                            {"metric": "queries", "points": [[now - 120, 135], [now - 10, 1]]},
                        ],
                    },
                },
            )
        finally:
            fetch.time.time = original
        by_id = {row["id"]: row for row in payload["insightRows"]}
        self.assertEqual(by_id["p99"]["value"], "2.8ms")
        self.assertEqual(by_id["p99"]["pin"], "p99 2.8ms")
        self.assertEqual(by_id["p50"]["value"], "1.1ms")
        self.assertEqual(by_id["qps"]["value"], "4.2/s")
        self.assertEqual(by_id["qps"]["pin"], "qps 4.2/s")
        self.assertEqual(by_id["qpm"]["value"], "255/min")
        self.assertEqual(by_id["qpm"]["pin"], "qpm 255/min")
        self.assertIn("p99: 2.8ms", payload["tooltip"])
        self.assertNotIn("9999", payload["tooltip"])
        pins = {row["id"]: row["pin"] for row in payload["numbers"]}
        self.assertEqual(pins["schema"], "schema 0")
        self.assertEqual(pins["p99"], "p99 2.8ms")
        self.assertEqual(pins["cpu"], "")
        self.assertEqual(pins["errors"], "errors 0")

    def test_range_averages_finished_buckets(self):
        now = 1_000_000
        original = fetch.time.time
        fetch.time.time = lambda: now
        try:
            payload = fetch.compose(
                ready_database(),
                deploys([]),
                empty_metrics(),
                empty_insights(),
                "acme",
                "main",
                {
                    "ok": True,
                    "status": 200,
                    "data": {
                        "interval": 60,
                        "series": [
                            {"metric": "latency_p99", "points": [[now - 180, 10], [now - 120, 30], [now - 10, 90]]},
                            {"metric": "queries", "points": [[now - 180, 60], [now - 120, 180], [now - 10, 9999]]},
                        ],
                    },
                },
                "6h",
            )
            gauges = fetch.window_gauges({
                "interval": 60,
                "series": [
                    {"metric": "primary_cpu_usage", "points": [[now - 180, 20], [now - 120, 40], [now - 10, 99]]},
                    {"metric": "replication_lag", "points": [[now - 180, 0], [now - 120, 2], [now - 10, 9]]},
                ],
            })
        finally:
            fetch.time.time = original
        by_id = {row["id"]: row for row in payload["insightRows"]}
        self.assertEqual(by_id["p99"]["value"], "20ms")
        self.assertEqual(by_id["qps"]["value"], "2/s")
        self.assertEqual(payload["period"], "6h")
        self.assertEqual(fetch.normalize_period("nope"), "1h")
        cpu = gauges[0]["values"][0]["value"]
        lag = gauges[1]["values"][0]["value"]
        self.assertEqual(cpu, 30)
        self.assertEqual(lag, 1)

    def test_charts_use_finished_buckets(self):
        now = 1_000_000
        original = fetch.time.time
        fetch.time.time = lambda: now
        try:
            metrics_payload = empty_metrics()
            metrics_payload["tablets"] = {
                "interval": 60,
                "series": [
                    {"metric": "primary_cpu_usage", "points": [[now - 180, 20], [now - 120, 40], [now - 10, 99]]},
                    {"metric": "primary_memory_usage", "points": [[now - 180, 50], [now - 120, 70], [now - 10, 99]]},
                ],
            }
            payload = fetch.compose(
                ready_database(),
                deploys([]),
                metrics_payload,
                empty_insights(),
                "acme",
                "main",
                {
                    "ok": True,
                    "status": 200,
                    "data": {
                        "interval": 60,
                        "series": [
                            {"metric": "latency_p50", "points": [[now - 180, 4], [now - 120, 6], [now - 10, 80]]},
                            {"metric": "latency_p99", "points": [[now - 180, 10], [now - 120, 30], [now - 10, 90]]},
                            {"metric": "queries", "points": [[now - 180, 60], [now - 120, 180], [now - 10, 9999]]},
                            {"metric": "queries", "points": [[now - 180, 60], [now - 120, 60], [now - 10, 1]]},
                        ],
                    },
                },
            )
            long_points = [[now - (96 - index) * 60, float(index)] for index in range(96)]
            long_chart = fetch.build_charts(
                {"interval": 60, "series": [{"metric": "latency_p99", "points": long_points}]},
                None,
            )
        finally:
            fetch.time.time = original
        charts = {chart["id"]: chart for chart in payload["charts"]}
        self.assertEqual([series["id"] for series in charts["latency"]["series"]], ["p50", "p99"])
        self.assertEqual(charts["latency"]["series"][1]["points"], [10, 30])
        self.assertEqual(charts["latency"]["unit"], "ms")
        self.assertEqual(charts["queries"]["series"][0]["points"], [2, 4])
        self.assertEqual(charts["queries"]["unit"], "/s")
        self.assertEqual(charts["host"]["scale"], "percent")
        self.assertEqual(charts["host"]["series"][0]["points"], [50, 70])
        self.assertEqual(charts["host"]["series"][1]["points"], [20, 40])
        self.assertEqual(fetch.compose(ready_database(), deploys([]), empty_metrics(), empty_insights(), "acme", "main")["charts"], [])
        reduced = long_chart[0]["series"][0]["points"]
        self.assertEqual(len(reduced), 48)
        self.assertEqual(reduced[0], 0.5)
        self.assertEqual(reduced[-1], 94.5)

    def test_branch_numbers_can_be_pinned(self):
        payload = fetch.compose(
            ready_database(open_schema_recommendations_count=28),
            deploys([]),
            {
                "ok": True,
                "status": 200,
                "data": {
                    "metrics": [
                        {"metric": "primary_cpu_usage", "values": [{"value": 48}]},
                        {"metric": "primary_memory_usage", "values": [{"value": 67}]},
                        {"metric": "replication_lag", "values": [{"value": 0}]},
                    ],
                    "disk_used_bytes": 16,
                    "disk_free_bytes": 54757998592,
                },
            },
            insights([
                {"error_count": 1, "normalized_sql": "select 1"},
                {"error_count": 1, "normalized_sql": "select 2"},
                {"error_count": 1, "normalized_sql": "select 3"},
                {"error_count": 1, "normalized_sql": "select 4"},
            ]),
            "acme",
            "main",
        )
        pins = {row["id"]: row for row in payload["numbers"]}
        self.assertEqual(pins["schema"]["pin"], "schema 28")
        self.assertEqual(pins["cpu"]["pin"], "cpu 48%")
        self.assertEqual(pins["memory"]["pin"], "mem 67%")
        self.assertEqual(pins["lag"]["pin"], "lag 0s")
        self.assertEqual(pins["disk"]["pin"], "disk 16 B/51 GiB")
        self.assertEqual(pins["connections"]["pin"], "")
        self.assertEqual(pins["errors"]["pin"], "errors 4")
        self.assertFalse(payload["needsToken"])

    def test_save_token_writes_a_private_file_and_hides_the_secret(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bar-token"
            secret = "id123:super-secret-value"
            previous = os.umask(0)
            try:
                fetch.save_token(path, "  " + secret + "\n")
            finally:
                os.umask(previous)
            self.assertEqual(path.read_text(encoding="utf-8"), secret + "\n")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertFalse(list(path.parent.glob(".bar-token.*")))
            self.assertEqual(fetch.load_token(path), secret)
            with self.assertRaises(fetch.ConfigError):
                fetch.save_token(path, "not a token")
            self.assertEqual(path.read_text(encoding="utf-8"), secret + "\n")
            os.environ["PS_PLUGIN_TOKEN_FILE"] = str(path)
            try:
                raw = self._capture_main(["fetch.py", "--save-token"], stdin_text=secret + "\n")
            finally:
                os.environ.pop("PS_PLUGIN_TOKEN_FILE", None)
        self.assertNotIn("super-secret-value", raw)
        self.assertTrue(json.loads(raw)["ok"])

    def test_save_token_never_uses_umask_write_and_replaces_a_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            parent.chmod(0o755)
            outside = parent / "outside"
            outside.write_text("keep\n", encoding="utf-8")
            outside.chmod(0o644)
            path = parent / "bar-token"
            path.symlink_to(outside)
            original = Path.write_text

            def refuse_umask_write(target, *args, **kwargs):
                raise AssertionError(f"write_text would publish {target} under the umask")

            Path.write_text = refuse_umask_write
            previous = os.umask(0)
            try:
                fetch.save_token(path, "id:secret")
            finally:
                os.umask(previous)
                Path.write_text = original
            self.assertFalse(path.is_symlink())
            self.assertEqual(outside.read_text(encoding="utf-8"), "keep\n")
            self.assertEqual(path.read_text(encoding="utf-8"), "id:secret\n")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(parent.stat().st_mode), 0o755)

    def test_default_token_directory_is_owner_only(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory) / "planetscale"
            original = fetch.TOKEN_PATH
            fetch.TOKEN_PATH = parent / "bar-token"
            previous = os.umask(0)
            try:
                fetch.save_token(fetch.TOKEN_PATH, "id:secret")
            finally:
                os.umask(previous)
                fetch.TOKEN_PATH = original
            self.assertEqual(stat.S_IMODE(parent.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE((parent / "bar-token").stat().st_mode), 0o600)

    def test_startup_restricts_default_dir_and_legacy_temp_file_and_warns_to_rotate(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory) / "planetscale"
            parent.mkdir(mode=0o755)
            parent.chmod(0o755)
            token_path = parent / "bar-token"
            token_path.write_text("id:secret\n", encoding="utf-8")
            token_path.chmod(0o600)
            legacy = parent / "bar-token.tmp"
            legacy.write_text("id:old-secret\n", encoding="utf-8")
            legacy.chmod(0o644)
            original = fetch.TOKEN_PATH
            fetch.TOKEN_PATH = token_path
            os.environ["PS_PLUGIN_TOKEN_FILE"] = str(token_path)
            try:
                first = json.loads(self._capture_main(["fetch.py", "acme", "app", "main"]))
                self.assertEqual(stat.S_IMODE(parent.stat().st_mode), 0o700)
                self.assertEqual(stat.S_IMODE(legacy.stat().st_mode), 0o600)
                self.assertTrue(first["needsToken"])
                self.assertIn("rotate", first["error"].lower())
                self.assertIn("0600", first["error"])
                # Subsequent polls continue warning until the user rotates/saves or deletes it.
                second = json.loads(self._capture_main(["fetch.py", "acme", "app", "main"]))
                self.assertTrue(second["needsToken"])
                self.assertIn("rotate", second["error"].lower())
                # Saving a rotated token removes the legacy temp file and restores access.
                saved = json.loads(
                    self._capture_main(["fetch.py", "--save-token"], stdin_text="id2:rotated-secret\n")
                )
                self.assertTrue(saved["ok"])
                self.assertFalse(legacy.exists())
                self.assertEqual(fetch.load_token(token_path), "id2:rotated-secret")
            finally:
                fetch.TOKEN_PATH = original
                os.environ.pop("PS_PLUGIN_TOKEN_FILE", None)

    def test_startup_restricts_default_dir_even_without_legacy_temp(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory) / "planetscale"
            parent.mkdir(mode=0o755)
            parent.chmod(0o755)
            token_path = parent / "bar-token"
            token_path.write_text("id:secret\n", encoding="utf-8")
            token_path.chmod(0o600)
            original = fetch.TOKEN_PATH
            fetch.TOKEN_PATH = token_path
            try:
                self.assertEqual(fetch.load_token(token_path), "id:secret")
            finally:
                fetch.TOKEN_PATH = original
            self.assertEqual(stat.S_IMODE(parent.stat().st_mode), 0o700)

    def test_legacy_temp_and_token_dir_checks_never_follow_symlinks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            outside_file = root / "outside-file"
            outside_file.write_text("untouched\n", encoding="utf-8")
            outside_file.chmod(0o644)

            parent = root / "planetscale"
            parent.mkdir(mode=0o755)
            parent.chmod(0o755)
            token_path = parent / "bar-token"
            token_path.write_text("id:secret\n", encoding="utf-8")
            token_path.chmod(0o600)
            legacy_link = parent / "bar-token.tmp"
            legacy_link.symlink_to(outside_file)

            with self.assertRaises(fetch.ConfigError):
                fetch.load_token(token_path)
            self.assertEqual(stat.S_IMODE(outside_file.stat().st_mode), 0o644)
            self.assertEqual(outside_file.read_text(encoding="utf-8"), "untouched\n")
            self.assertTrue(legacy_link.is_symlink())

            # Saving also refuses to modify or follow the legacy symlink target.
            fetch.save_token(token_path, "id2:new-secret")
            self.assertEqual(stat.S_IMODE(outside_file.stat().st_mode), 0o644)
            self.assertEqual(outside_file.read_text(encoding="utf-8"), "untouched\n")
            self.assertTrue(legacy_link.is_symlink())

            # Default token directory as a symlink must never be followed or chmodded.
            outside_dir = root / "outside-dir"
            outside_dir.mkdir(mode=0o755)
            outside_dir.chmod(0o755)
            dir_link = root / "planetscale-link"
            dir_link.symlink_to(outside_dir)
            original = fetch.TOKEN_PATH
            fetch.TOKEN_PATH = dir_link / "bar-token"
            try:
                with self.assertRaises(fetch.ConfigError):
                    fetch.load_token(fetch.TOKEN_PATH)
                with self.assertRaises(fetch.ConfigError):
                    fetch.save_token(fetch.TOKEN_PATH, "id3:secret")
            finally:
                fetch.TOKEN_PATH = original
            self.assertEqual(stat.S_IMODE(outside_dir.stat().st_mode), 0o755)
            self.assertFalse((outside_dir / "bar-token").exists())

    def test_load_token_refuses_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "real-token"
            target.write_text("id:secret\n", encoding="utf-8")
            target.chmod(0o600)
            link = root / "bar-token"
            link.symlink_to(target)
            with self.assertRaises(fetch.ConfigError):
                fetch.load_token(link)

    def test_hardlink_and_empty_token_file_env_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            token_path = root / "bar-token"
            token_path.write_text("id:secret\n", encoding="utf-8")
            token_path.chmod(0o600)
            legacy = root / "bar-token.tmp"
            legacy.write_text("id:old\n", encoding="utf-8")
            legacy.chmod(0o644)
            other_link = root / "extra-link"
            os.link(legacy, other_link)
            with self.assertRaises(fetch.ConfigError) as ctx:
                fetch.load_token(token_path)
            self.assertIn("hard link", str(ctx.exception).lower())
            # save_token must not report removal if the legacy file is a hardlink
            self.assertFalse(fetch.save_token(token_path, "id2:new"))
            self.assertTrue(legacy.exists())

            # Empty PS_PLUGIN_TOKEN_FILE falls back to TOKEN_PATH rather than CWD
            self.assertEqual(fetch._resolve_token_path(""), fetch.TOKEN_PATH)
            with self.assertRaises(fetch.ConfigError):
                fetch._resolve_token_path("/")

    def test_redirect_handler_rejects_redirects_without_following(self):
        handler = fetch._NoRedirectHandler()
        req = fetch.urllib.request.Request("https://api.planetscale.com/v1/test")
        from io import BytesIO
        fp = BytesIO(b"redirect")
        self.assertIsNone(
            handler.redirect_request(req, fp, 302, "Found", {"Location": "http://evil.example/"}, "http://evil.example/")
        )
        for code in (301, 302, 303, 307, 308):
            method = getattr(handler, f"http_error_{code}")
            with self.assertRaises(fetch.urllib.error.HTTPError) as ctx:
                method(req, fp, code, "Redirect", {"Location": "https://evil.example/steal"})
            self.assertEqual(ctx.exception.code, code)
            ctx.exception.close()

    def test_request_rejects_non_finite_json_non_dict_and_oversized_response(self):
        from io import BytesIO

        class FakeResponse:
            def __init__(self, payload):
                self._buf = BytesIO(payload)

            def read(self, size=-1):
                return self._buf.read(size)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        original_open = fetch._OPENER.open
        try:
            for bad_body in (b'{"v": NaN}', b'{"v": Infinity}', b'[1, 2, 3]', b'<html>portal</html>', b'\xff\xfe'):
                fetch._OPENER.open = lambda req, timeout=None, b=bad_body: FakeResponse(b)
                with self.assertRaises(fetch.ApiError) as ctx:
                    fetch.request("id:secret", "/organizations/acme/databases/app")
                self.assertEqual(ctx.exception.status, 0)

            oversized = b"a" * (fetch.MAX_RESPONSE_BYTES + 10)
            fetch._OPENER.open = lambda req, timeout=None: FakeResponse(oversized)
            with self.assertRaises(fetch.ApiError) as ctx:
                fetch.request("id:secret", "/organizations/acme/databases/app")
            self.assertIn("too large", ctx.exception.body.lower())

            # Expired deadline fails immediately without network I/O
            with self.assertRaises(fetch.ApiError) as ctx:
                fetch.request("id:secret", "/organizations/acme/databases/app", deadline=fetch.time.monotonic() - 1)
            self.assertIn("timed out", ctx.exception.body.lower())
        finally:
            fetch._OPENER.open = original_open

    def test_slug_validation_and_path_traversal_rejection(self):
        for bad in ("..", ".", "../other", "acme/evil", "-flag", "foo bar", "a\nb", "a" * 129):
            self.assertFalse(fetch._is_valid_slug(bad), bad)
        for good in ("acme", "my-org_1", "main", "release.v2"):
            self.assertTrue(fetch._is_valid_slug(good), good)

        res = fetch.collect("id:secret", "acme/../other", "app", "main")
        self.assertIn("Invalid organization", res["error"])
        res_branch = fetch.collect("id:secret", "acme", "app", "../../other")
        self.assertIn("Invalid branch", res_branch["error"])

        branches = fetch.branch_names(
            {"ok": True, "data": {"data": [{"name": "main"}, {"name": "../evil"}, {"name": "dev/test"}, {"name": "staging"}]}},
            "main",
        )
        self.assertEqual(branches, ["main", "staging"])

    def test_safe_planetscale_url_enforces_host_and_authority(self):
        valid = "https://app.planetscale.com/acme/app/deploy-requests/12"
        self.assertEqual(fetch.safe_planetscale_url(valid), valid)
        self.assertEqual(fetch.safe_planetscale_url("https://app.planetscale.com:443/acme/app"), "https://app.planetscale.com:443/acme/app")
        for bad in (
            "http://app.planetscale.com/acme/app",
            "https://evil.example/acme/app",
            "https://app.planetscale.com@evil.example/acme/app",
            "https://user:pass@app.planetscale.com/acme/app",
            "https://app.planetscale.com:8443/acme/app",
            "https://app.planetscale.com\\@evil.example/",
            "https://app.planetscale.com/acme\napp",
            "https://app.planetscale.com/acme\u202eapp",
            "https://",
            "https://app.planetscale.com/" + ("a" * 2100),
        ):
            self.assertEqual(fetch.safe_planetscale_url(bad), "", bad)

        payload = fetch.compose(
            ready_database(html_url="https://evil.example/phish"),
            deploys([{"number": 1, "branch": "feat", "html_url": "https://app.planetscale.com@evil.example/1"}]),
            empty_metrics(),
            empty_insights(),
            "acme",
            "app",
        )
        self.assertEqual(payload["url"], "https://app.planetscale.com/acme/app")
        self.assertEqual(payload["deployItems"][0]["url"], "")

    def test_token_validation_rejects_control_and_non_ascii_and_oversized(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bar-token"
            for bad in ("id:sec\x00ret", "id:sec\x1bret", "id:sec\x7fret", "id:sec\u200bret", "id:sec\nret"):
                with self.assertRaises(fetch.ConfigError):
                    fetch.save_token(path, bad)
            # Oversized token file is rejected cleanly without silent truncation
            path.write_text((" " * 100) + "id:" + ("a" * 400) + "\n", encoding="utf-8")
            path.chmod(0o600)
            with self.assertRaises(fetch.ConfigError):
                fetch.load_token(path)

    def test_malformed_payloads_and_markup_and_bidi_are_sanitized(self):
        payload = fetch.compose(
            {
                "name": "app\n<img src=\"https://evil.invalid/x\">\u202e",
                "state": "ready\ninjected line",
                "ready": True,
                "open_schema_recommendations_count": "not-a-number",
            },
            {"ok": True, "status": 200, "data": {"data": ["not-a-dict", {"number": True, "branch": "feat\x1b[31m", "state": "open\nbad"}]}},
            {
                "ok": True,
                "status": 200,
                "data": {
                    "metrics": [
                        "bad",
                        {"metric": "primary_cpu_usage", "values": [{"value": float("nan")}, {"value": float("inf")}, {"value": True}, {"value": 12.5}]},
                    ],
                    "disk_used_bytes": float("inf"),
                },
                "tablets": {"interval": -10, "series": [{"metric": "primary_cpu_usage", "points": [[1000, float("nan")], [1060, 20]]}]},
            },
            {"ok": True, "status": 200, "data": {"data": [{"error_count": "bad"}, {"error_count": 3, "normalized_sql": "select 1\x1b[2J\u202e"}]}},
            "acme",
            "main",
            {"ok": True, "status": 200, "data": {"interval": "bad", "series": [{"metric": "latency_p99", "points": [[1000, float("inf")], [1060, 5]]}]}},
        )
        encoded = json.dumps(payload, allow_nan=False)
        self.assertNotIn("\x1b", encoded)
        self.assertNotIn("\u202e", encoded)
        self.assertNotIn("\n", payload["state"])
        self.assertEqual(payload["queryErrorCount"], 3)

    def test_stale_temp_files_cleaned_up_safely(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            token_path = root / "bar-token"
            token_path.write_text("id:secret\n", encoding="utf-8")
            token_path.chmod(0o600)
            stale = root / ".bar-token.0123456789abcdef"
            stale.write_text("id:old\n", encoding="utf-8")
            stale.chmod(0o600)
            old_time = fetch.time.time() - 120
            os.utime(stale, (old_time, old_time))
            fresh = root / ".bar-token.fedcba9876543210"
            fresh.write_text("id:in-flight\n", encoding="utf-8")
            fresh.chmod(0o600)

            self.assertEqual(fetch.load_token(token_path), "id:secret")
            self.assertFalse(stale.exists())
            self.assertTrue(fresh.exists())

    def test_save_token_reads_from_stdin_and_ignores_env_var(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bar-token"
            os.environ["PS_PLUGIN_TOKEN_FILE"] = str(path)
            os.environ["PS_PLUGIN_TOKEN_VALUE"] = "env-id:env-secret"
            try:
                # Empty stdin must not fall back to PS_PLUGIN_TOKEN_VALUE
                rejected = json.loads(self._capture_main(["fetch.py", "--save-token"], stdin_text=""))
                self.assertFalse(rejected["ok"])
                self.assertFalse(path.exists())
                raw = self._capture_main(["fetch.py", "--save-token"], stdin_text="stdin-id:stdin-secret\n")
            finally:
                os.environ.pop("PS_PLUGIN_TOKEN_FILE", None)
                os.environ.pop("PS_PLUGIN_TOKEN_VALUE", None)
            self.assertTrue(json.loads(raw)["ok"])
            self.assertNotIn("stdin-secret", raw)
            self.assertEqual(fetch.load_token(path), "stdin-id:stdin-secret")

    def test_missing_token_asks_for_one(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "missing-token"
            os.environ["PS_PLUGIN_TOKEN_FILE"] = str(missing)
            try:
                payload = json.loads(self._capture_main(["fetch.py", "acme", "app", "main"]))
            finally:
                os.environ.pop("PS_PLUGIN_TOKEN_FILE", None)
        self.assertTrue(payload["needsToken"])
        self.assertIn("No service token", payload["error"])

    def _capture_main(self, argv, stdin_text=None):
        from io import StringIO
        original_stdout = sys.stdout
        original_stdin = sys.stdin
        buffer = StringIO()
        sys.stdout = buffer
        if stdin_text is not None:
            sys.stdin = StringIO(stdin_text)
        try:
            fetch.main(argv)
        finally:
            sys.stdout = original_stdout
            sys.stdin = original_stdin
        return buffer.getvalue()

    def test_unauthorized(self):
        self.assertIn("Unauthorized", fetch.database_error(401))

    def test_error_kinds_distinguish_network_and_token_failures(self):
        original_request = fetch.request
        try:
            def fail_network(*args, **kwargs):
                raise fetch.ApiError(0, "network down", "/organizations/acme/databases/app")

            fetch.request = fail_network
            offline = fetch.collect("id:secret", "acme", "app", "main")
            self.assertEqual(offline["tone"], "offline")
            self.assertEqual(offline["errorKind"], "network")
            self.assertFalse(offline["needsToken"])

            def fail_auth(*args, **kwargs):
                raise fetch.ApiError(401, "unauthorized", "/organizations/acme/databases/app")

            fetch.request = fail_auth
            auth = fetch.collect("id:secret", "acme", "app", "main")
            self.assertEqual(auth["tone"], "token")
            self.assertEqual(auth["errorKind"], "token")
            self.assertTrue(auth["needsToken"])

            def fail_server(*args, **kwargs):
                raise fetch.ApiError(500, "boom", "/organizations/acme/databases/app")

            fetch.request = fail_server
            server = fetch.collect("id:secret", "acme", "app", "main")
            self.assertEqual(server["tone"], "bad")
            self.assertEqual(server["errorKind"], "error")
            self.assertFalse(server["needsToken"])
        finally:
            fetch.request = original_request

    def test_token_file_must_be_private(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bar-token"
            path.write_text("id:secret\n", encoding="utf-8")
            path.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IROTH)
            with self.assertRaises(fetch.ConfigError):
                fetch.load_token(path)
            path.chmod(stat.S_IRUSR | stat.S_IWUSR)
            self.assertEqual(fetch.load_token(path), "id:secret")

    def test_open_deploy_without_cutover_stays_ok(self):
        payload = fetch.compose(
            ready_database(),
            deploys([{
                "number": 3,
                "branch": "add-index",
                "into_branch": "main",
                "state": "open",
                "deployment_state": "ready",
            }]),
            empty_metrics(),
            empty_insights(),
            "acme",
            "main",
        )
        self.assertEqual(payload["tone"], "ok")
        self.assertIn("#3 add-index → main · ready", payload["tooltip"])

    def test_sleeping_is_warn_and_failed_deploy_is_bad(self):
        sleeping = fetch.compose(
            ready_database(state="sleeping", ready=False),
            deploys([]),
            empty_metrics(),
            empty_insights(),
            "acme",
            "main",
        )
        self.assertEqual(sleeping["tone"], "warn")
        failed = fetch.compose(
            ready_database(),
            deploys([{
                "number": 9,
                "branch": "bad",
                "into_branch": "main",
                "deployment_state": "error",
            }]),
            empty_metrics(),
            empty_insights(),
            "acme",
            "main",
        )
        self.assertEqual(failed["tone"], "bad")


class QmlSafetyTests(unittest.TestCase):
    def test_every_qml_text_uses_plain_text(self):
        repo = Path(__file__).resolve().parent
        for name in ("widget.qml", "StatusPanel.qml"):
            source = (repo / name).read_text(encoding="utf-8")
            lines = source.splitlines()
            for index, line in enumerate(lines):
                stripped = line.strip()
                if stripped == "Text {" or stripped.endswith(" Text {"):
                    block = "\n".join(lines[index : index + 18])
                    self.assertIn(
                        "textFormat: Text.PlainText",
                        block,
                        f"Missing textFormat: Text.PlainText in {name}:{index + 1}",
                    )

    def test_qml_uses_isolated_python_stdin_and_no_env_secret_or_shell(self):
        repo = Path(__file__).resolve().parent
        panel = (repo / "StatusPanel.qml").read_text(encoding="utf-8")
        self.assertNotIn("PS_PLUGIN_TOKEN_VALUE", panel)
        self.assertNotIn("bar.run(", panel)
        self.assertIn('["python3", "-I", root.fetchScript, "--save-token"]', panel)
        self.assertIn('["python3", "-I", root.fetchScript, org, database, branch, root.metricPeriod]', panel)
        self.assertIn("neutralizeMarkup(", panel)
        self.assertIn("app\\.planetscale\\.com", panel)
        self.assertIn("Util.clamp(", panel)


if __name__ == "__main__":
    unittest.main()
