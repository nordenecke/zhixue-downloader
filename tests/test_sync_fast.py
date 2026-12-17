"""同步「高效模式」配置、限速器与 CLI/GUI 接线回归测试。"""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from zx.config import Config
from zx.sync import (
    SyncPlan,
    SubjectPlan,
    _Syncer,
    sync_image_settings,
)
from zx.throttle import (
    RiskStop,
    Throttle,
    TransientError,
    make_sync_throttle,
    sync_fast_enabled,
)


class SyncFastConfigTestCase(unittest.TestCase):
    def test_defaults_enable_fast_mode(self):
        cfg = Config()
        self.assertTrue(sync_fast_enabled(cfg))
        self.assertEqual(cfg["sync_fast_min_delay"], 0.0)
        self.assertEqual(cfg["sync_fast_max_delay"], 0.02)
        self.assertEqual(cfg["sync_fast_concurrency"], 6)
        self.assertEqual(cfg["sync_fast_image_threads"], 12)

        throttle = make_sync_throttle(cfg)
        self.assertEqual(
            (
                throttle.min_delay,
                throttle.max_delay,
                throttle.concurrency,
                throttle.retries,
            ),
            (0.0, 0.02, 6, 4),
        )
        threads, image_throttle = sync_image_settings(cfg)
        self.assertEqual(threads, 12)
        self.assertIsInstance(image_throttle, Throttle)
        self.assertEqual(
            (image_throttle.min_delay, image_throttle.max_delay,
             image_throttle.concurrency, image_throttle.retries),
            (0.0, 0.02, 8, 2),
        )

    def test_fast_mode_can_be_disabled_in_config(self):
        cfg = Config({"sync_fast_mode": False})
        self.assertFalse(sync_fast_enabled(cfg))
        throttle = make_sync_throttle(cfg)
        self.assertEqual(
            (throttle.min_delay, throttle.max_delay, throttle.concurrency),
            (0.35, 1.1, 2),
        )
        threads, image_throttle = sync_image_settings(cfg)
        self.assertEqual(threads, 6)
        self.assertIsNone(image_throttle)

    def test_custom_fast_settings_and_overrides(self):
        cfg = Config(
            {
                "sync_fast_min_delay": 0.01,
                "sync_fast_max_delay": 0.05,
                "sync_fast_concurrency": 4,
                "sync_fast_image_threads": 16,
                "sync_fast_image_concurrency": 5,
                "throttle_retries": 2,
            }
        )
        throttle = make_sync_throttle(cfg, concurrency_override=9)
        self.assertEqual(
            (throttle.min_delay, throttle.max_delay, throttle.concurrency,
             throttle.retries),
            (0.01, 0.05, 9, 2),
        )
        threads, image_throttle = sync_image_settings(cfg, threads_override=6)
        self.assertEqual(threads, 6)
        # 图片线程被显式覆盖后，并发上限取 min(线程数, 配置上限)
        self.assertEqual(image_throttle.concurrency, 5)
        self.assertEqual(
            (image_throttle.min_delay, image_throttle.max_delay),
            (0.01, 0.05),
        )

    def test_explicit_flag_overrides_config(self):
        cfg = Config({"sync_fast_mode": False})
        self.assertTrue(sync_fast_enabled(cfg, True))
        self.assertFalse(sync_fast_enabled(Config(), False))
        self.assertFalse(sync_fast_enabled({"sync_fast_mode": "false"}))
        self.assertTrue(sync_fast_enabled({"sync_fast_mode": "1"}))
        self.assertTrue(sync_fast_enabled({}))

    def test_config_roundtrip_fast_fields(self):
        with TemporaryDirectory() as td:
            path = Path(td) / "zhixue_config.json"
            cfg = Config(path=path)
            cfg["sync_fast_mode"] = False
            cfg["sync_fast_concurrency"] = 8
            cfg["sync_fast_image_threads"] = 20
            cfg["sync_fast_min_delay"] = 0.03
            cfg["sync_fast_max_delay"] = 0.09
            cfg.save()
            loaded = Config.load(path)
            self.assertFalse(loaded["sync_fast_mode"])
            self.assertEqual(loaded["sync_fast_concurrency"], 8)
            self.assertEqual(loaded["sync_fast_image_threads"], 20)
            self.assertEqual(loaded["sync_fast_min_delay"], 0.03)
            self.assertEqual(loaded["sync_fast_max_delay"], 0.09)

    def test_fast_throttle_keeps_circuit_breaker_and_retry(self):
        throttle = Throttle(min_delay=0, max_delay=0, concurrency=2, retries=1)

        # 1) RiskStop 不再重试，且会立刻熔断其他并发线程
        calls = []

        def hit_risk():
            calls.append("risk")
            raise RiskStop("请求太频繁（HTTP 429）", kind="rate", code=429)

        with self.assertRaises(RiskStop):
            throttle.call(hit_risk)
        self.assertEqual(calls, ["risk"])
        self.assertTrue(throttle.is_stopped)
        self.assertIn("429", throttle.stop_reason)
        with self.assertRaises(RiskStop):
            with throttle.slot():
                self.fail("熔断后不应再发出请求")

        # 2) 临时错误仍会按配置重试，不得把 5xx 当成风控直接停
        retry_throttle = Throttle(min_delay=0, max_delay=0, concurrency=2, retries=1)
        attempts = []

        def flaky():
            attempts.append(1)
            if len(attempts) == 1:
                raise TransientError("HTTP 503")
            return "ok"

        with patch.object(retry_throttle, "backoff_sleep", lambda *_: None):
            self.assertEqual(retry_throttle.call(flaky), "ok")
        self.assertEqual(len(attempts), 2)
        self.assertFalse(retry_throttle.is_stopped)

    def test_syncer_passes_image_throttle_to_image_downloader(self):
        throttle = Throttle(min_delay=0, max_delay=0, concurrency=3, retries=1)
        with TemporaryDirectory() as td:
            runner = _Syncer(
                SimpleNamespace(),
                SimpleNamespace(),
                Path(td),
                ("json",),
                threads=5,
                image_throttle=throttle,
            )
        self.assertIs(runner.image_downloader.throttle, throttle)
        self.assertEqual(runner.image_downloader.threads, 5)


class SyncFastCliTestCase(unittest.TestCase):
    def _run_cmd(self, cfg, args, fake_plan):
        import zhixue_downloader as zd

        class FakeStats:
            stopped = False
            errors = []

            def as_dict(self):
                return {"ok": True}

        fake_client = SimpleNamespace(throttle=object())
        with patch.object(
            zd, "ensure_client", return_value=fake_client
        ) as ensure_mocked, patch(
            "zx.report.ReportClient", return_value=object()
        ) as report_mocked, patch(
            "zx.sync.build_sync_plan", return_value=fake_plan
        ), patch(
            "zx.sync.sync_user_data", return_value=FakeStats()
        ) as sync_mocked:
            rc = zd.cmd_sync(cfg, args)
        return rc, ensure_mocked, report_mocked, sync_mocked

    def test_cli_parser_fast_flags(self):
        import zhixue_downloader as zd

        parser = zd.build_parser()
        default = parser.parse_args(["sync"])
        self.assertIsNone(default.fast)
        self.assertIsNone(default.fast_concurrency)

        disabled = parser.parse_args(["sync", "--no-fast", "--fast-concurrency", "9"])
        self.assertFalse(disabled.fast)
        self.assertEqual(disabled.fast_concurrency, 9)
        enabled = parser.parse_args(["sync", "--fast"])
        self.assertTrue(enabled.fast)

    def test_cmd_sync_uses_fast_mode_by_default(self):
        cfg = Config({"token": "x", "sync_formats": ["json", "md"]})
        with TemporaryDirectory() as td:
            args = SimpleNamespace(
                root=str(Path(td) / "out"),
                formats=None,
                full=True,
                json=True,
                json_raw=True,
                threads=None,
                subjects=None,
                yes=True,
                refresh=False,
                fast=None,
                fast_concurrency=None,
            )
            plan = SyncPlan(
                root=Path(args.root),
                formats=("json", "md"),
                years=[],
                subjects=[],
            )
            rc, ensure_mocked, report_mocked, sync_mocked = self._run_cmd(
                cfg, args, plan
            )
        self.assertEqual(rc, 0)
        ensure_kwargs = ensure_mocked.call_args.kwargs
        api_throttle = ensure_kwargs["throttle"]
        self.assertIsInstance(api_throttle, Throttle)
        self.assertEqual(
            (api_throttle.min_delay, api_throttle.max_delay,
             api_throttle.concurrency, api_throttle.retries),
            (0.0, 0.02, 6, 4),
        )
        self.assertIs(report_mocked.call_args.kwargs["throttle"], api_throttle)
        kwargs = sync_mocked.call_args.kwargs
        self.assertEqual(kwargs["threads"], 12)
        self.assertIsInstance(kwargs["image_throttle"], Throttle)
        self.assertEqual(kwargs["image_throttle"].concurrency, 8)
        self.assertEqual(kwargs["image_throttle"].min_delay, 0.0)

    def test_cmd_sync_no_fast_uses_normal_throttle(self):
        cfg = Config(
            {
                "token": "x",
                "sync_fast_mode": False,
                "throttle_min_delay": 0.5,
                "throttle_max_delay": 1.2,
                "throttle_concurrency": 3,
                "throttle_retries": 2,
            }
        )
        with TemporaryDirectory() as td:
            args = SimpleNamespace(
                root=str(Path(td) / "out"),
                formats=None,
                full=False,
                json=False,
                json_raw=False,
                threads=None,
                subjects=[],
                yes=True,
                refresh=False,
                fast=None,
                fast_concurrency=None,
            )
            plan = SyncPlan(
                root=Path(args.root),
                formats=("json", "md"),
                years=[],
                subjects=[],
            )
            rc, ensure_mocked, _, sync_mocked = self._run_cmd(cfg, args, plan)
        self.assertEqual(rc, 0)
        api_throttle = ensure_mocked.call_args.kwargs["throttle"]
        self.assertEqual(
            (api_throttle.min_delay, api_throttle.max_delay,
             api_throttle.concurrency, api_throttle.retries),
            (0.5, 1.2, 3, 2),
        )
        kwargs = sync_mocked.call_args.kwargs
        self.assertEqual(kwargs["threads"], 6)
        self.assertIsNone(kwargs["image_throttle"])

    def test_cmd_sync_no_fast_flag_overrides_config(self):
        cfg = Config({"token": "x", "sync_fast_mode": True})
        with TemporaryDirectory() as td:
            args = SimpleNamespace(
                root=str(Path(td) / "out"),
                formats=None,
                full=False,
                json=False,
                json_raw=False,
                threads=None,
                subjects=[],
                yes=True,
                refresh=False,
                fast=False,
                fast_concurrency=None,
            )
            plan = SyncPlan(
                root=Path(args.root),
                formats=("json", "md"),
                years=[],
                subjects=[],
            )
            rc, ensure_mocked, _, sync_mocked = self._run_cmd(cfg, args, plan)
        self.assertEqual(rc, 0)
        api_throttle = ensure_mocked.call_args.kwargs["throttle"]
        self.assertEqual(
            (api_throttle.min_delay, api_throttle.max_delay,
             api_throttle.concurrency),
            (0.35, 1.1, 2),
        )
        self.assertIsNone(sync_mocked.call_args.kwargs["image_throttle"])


class SyncFastGuiTestCase(unittest.TestCase):
    def test_gui_has_fast_controls_and_saves_settings(self):
        import tkinter as tk

        try:
            from zx.gui import App
        except ImportError as exc:  # pragma: no cover - 无 tkinter 环境
            self.skipTest(str(exc))

        with TemporaryDirectory() as td:
            root = Path(td)
            config_dir = root / "config"
            config_dir.mkdir()
            config_path = config_dir / "zhixue_config.json"
            cfg = Config(
                {
                    "token": "",
                    "sync_dir": str(root / "sync"),
                    "sync_formats": ["json", "md"],
                },
                path=config_path,
            )
            try:
                app = App(cfg)
            except tk.TclError as exc:
                self.skipTest(f"无图形环境：{exc}")
            try:
                app.withdraw()
                app.update_idletasks()
                self.assertTrue(app.sync_fast_var.get())
                self.assertTrue(app.btn_sync.winfo_exists())
                app.sync_fast_var.set(False)
                app.sync_fast_concurrency_var.set(4)
                app.sync_fast_image_threads_var.set(10)
                app.sync_fast_min_var.set(0.01)
                app.sync_fast_max_var.set(0.04)
                app.save_settings()
                self.assertFalse(app.config_data["sync_fast_mode"])
                self.assertEqual(app.config_data["sync_fast_concurrency"], 4)
                self.assertEqual(app.config_data["sync_fast_image_threads"], 10)
                self.assertEqual(app.config_data["sync_fast_min_delay"], 0.01)
                self.assertEqual(app.config_data["sync_fast_max_delay"], 0.04)
                saved = Config.load(config_path)
                self.assertFalse(saved["sync_fast_mode"])
                self.assertEqual(saved["sync_fast_concurrency"], 4)
            finally:
                app._stop = True
                app.destroy()


if __name__ == "__main__":
    unittest.main()
