# -*- coding: utf-8 -*-
"""账号区结果提示：校验要分清失效与无法确认，自动刷新要说明成功/无需刷新/失败。"""
from __future__ import annotations

import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from zx.api import AuthError, TokenCheck, ZhixueClient, ZhixueError


class TokenCheckClassificationTests(unittest.TestCase):
    def test_valid_token(self):
        client = ZhixueClient("token-ok")
        with mock.patch.object(client, "_www_get", return_value="") as get:
            result = client.check_token_result()
            self.assertEqual(result.status, "valid")
            self.assertTrue(result.ok)
            # 旧调用方仍可使用布尔接口，语义与细分结果一致。
            self.assertTrue(client.check_token())
        self.assertEqual(get.call_args_list[0].args, ("/container/app/checkToken", {"token": "token-ok"}))

    def test_platform_auth_error_is_expired(self):
        client = ZhixueClient("token-old")
        with mock.patch.object(client, "_www_get", side_effect=AuthError(3001, "登录已失效", "/x")):
            result = client.check_token_result()
            self.assertEqual(result.status, "expired")
            self.assertFalse(result.ok)
            self.assertIn("登录已失效", result.message)
            self.assertFalse(client.check_token())

    def test_network_error_is_not_reported_as_expired(self):
        client = ZhixueClient("token-still-unknown")
        error = ZhixueError("NETWORK", "网络请求失败：连接超时", "/x")
        with mock.patch.object(client, "_www_get", side_effect=error):
            result = client.check_token_result()
        self.assertEqual(result.status, "error")
        self.assertFalse(result.ok)
        self.assertIn("连接超时", result.message)
        self.assertFalse(client.check_token())

    def test_missing_token_does_not_call_network(self):
        client = ZhixueClient("   ")
        with mock.patch.object(client, "_www_get") as get:
            result = client.check_token_result()
        self.assertEqual(result.status, "missing")
        get.assert_not_called()


class FakeClient:
    def __init__(self, result: TokenCheck):
        self.result = result
        self.calls = 0

    def check_token_result(self) -> TokenCheck:
        self.calls += 1
        return self.result


class AccountFeedbackGuiTests(unittest.TestCase):
    def setUp(self):
        import tkinter as tk

        from zx import gui
        from zx.config import Config

        self.gui = gui
        self.td = TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        root = Path(self.td.name)
        config_dir = root / "config"
        config_dir.mkdir()
        self.cfg = Config(
            {
                "token": "opaque-old-token",
                "uid": "1001",
                "sync_dir": str(root / "sync"),
                "sync_formats": ["json", "md"],
                "chrome_profile": str(root / "edge-profile"),
            },
            path=config_dir / "zhixue_config.json",
        )
        try:
            self.app = gui.App(self.cfg)
        except tk.TclError as exc:
            self.skipTest(f"无图形环境：{exc}")
        self.app.withdraw()
        self.app._stop = True
        self.app.refresh_login_state()

    def tearDown(self):
        app = getattr(self, "app", None)
        if app is not None:
            try:
                app._stop = True
                app.destroy()
            except Exception:  # noqa: BLE001
                pass

    def _pump_until(self, predicate, timeout: float = 4.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.app.update()
            if predicate():
                return
            time.sleep(0.01)
        self.fail(f"等待界面更新超时：{self.app.account_feedback_var.get()}")

    def _wait_idle(self):
        self._pump_until(lambda: not self.app._busy)

    def _log(self) -> str:
        return self.app.log_text.get("1.0", "end")

    def test_header_has_visible_feedback_and_clear_uniform_labels(self):
        self.app.update_idletasks()
        self.assertIn("点「校验」", self.app.account_feedback_var.get())
        self.assertEqual(str(self.app.account_feedback_label.cget("style")), "AccountHint.TLabel")
        self.assertEqual(str(self.app.btn_login.cget("text")), "刷新登录态 ▾")
        for button in (
            self.app.btn_sync_top,
            self.app.btn_sync,
            self.app.btn_sync_bar,
            self.app.btn_sync_settings,
        ):
            self.assertEqual(str(button.cget("text")), "立即同步")

    def test_check_without_token_explains_it_without_network(self):
        self.app.config_data.token = ""
        self.app.refresh_login_state()
        fake = FakeClient(TokenCheck("valid"))
        self.app._client = lambda: fake
        self.app.on_check_token()
        self._pump_until(lambda: "校验未执行" in self.app.account_feedback_var.get())
        self._pump_until(lambda: "校验未执行" in self._log())
        self.assertIn("尚未设置", self.app.account_feedback_var.get())
        self.assertEqual(str(self.app.account_feedback_label.cget("style")), "AccountWarn.TLabel")
        self.assertEqual(fake.calls, 0)
        self.assertIn("校验未执行", self._log())

    def test_check_success_is_shown_at_top_and_in_header(self):
        fake = FakeClient(TokenCheck("valid"))
        self.app._client = lambda: fake
        self.app.on_check_token()
        self._wait_idle()
        expected = "校验成功：平台已确认当前登录态有效。"
        self.assertEqual(self.app.account_feedback_var.get(), expected)
        self.assertEqual(str(self.app.account_feedback_label.cget("style")), "AccountOk.TLabel")
        self.assertEqual(self.app._login_verified, "valid")
        self.assertEqual(str(self.app.login_label.cget("text")), "登录态：有效（平台校验通过）")
        self.assertIn(expected, self._log())
        self.assertEqual(fake.calls, 1)

    def test_check_expired_is_error_and_updates_header(self):
        fake = FakeClient(TokenCheck("expired", "登录态失效", 3001))
        self.app._client = lambda: fake
        self.app.on_check_token()
        self._wait_idle()
        expected = "校验失败：登录态已失效，请点「刷新登录态」重新获取。"
        self.assertEqual(self.app.account_feedback_var.get(), expected)
        self.assertEqual(str(self.app.account_feedback_label.cget("style")), "AccountError.TLabel")
        self.assertEqual(self.app._login_verified, "invalid")
        self.assertEqual(str(self.app.login_label.cget("text")), "登录态：已失效（平台校验）")
        self.assertIn(expected, self._log())

    def test_check_network_problem_is_unfinished_not_expired(self):
        fake = FakeClient(TokenCheck("error", "网络请求失败：连接超时", "NETWORK"))
        self.app._client = lambda: fake
        self.app.on_check_token()
        self._wait_idle()
        text = self.app.account_feedback_var.get()
        self.assertTrue(text.startswith("校验未完成："))
        self.assertIn("连接超时", text)
        self.assertIn("这不代表登录态已失效", text)
        self.assertEqual(str(self.app.account_feedback_label.cget("style")), "AccountWarn.TLabel")
        self.assertNotIn("已失效", str(self.app.login_label.cget("text")))
        self.assertIn("校验未完成", self._log())

    def test_auto_refresh_says_no_need_when_current_token_is_valid(self):
        fake = FakeClient(TokenCheck("valid"))
        self.app._client = lambda: fake
        with mock.patch.object(self.gui.chrome_mod, "ensure_login") as ensure:
            self.app.on_auto_login("edge")
            self._wait_idle()
        expected = "无需刷新：平台已确认当前登录态仍然有效。"
        self.assertEqual(self.app.account_feedback_var.get(), expected)
        self.assertEqual(str(self.app.account_feedback_label.cget("style")), "AccountOk.TLabel")
        self.assertIn(expected, self._log())
        ensure.assert_not_called()
        self.assertEqual(self.cfg.token, "opaque-old-token")
        self.assertEqual(self.app._login_verified, "valid")

    def test_auto_refresh_reports_success_after_new_token_is_confirmed(self):
        old_fake = FakeClient(TokenCheck("expired", "已过期", 3001))
        new_fake = FakeClient(TokenCheck("valid"))
        self.app._client = lambda: old_fake
        with mock.patch.object(self.gui.chrome_mod, "ensure_login", return_value=(
            "opaque-new-token", "2002", {"tlsysSessionId": "session-new"}
        )) as ensure, mock.patch.object(self.gui, "ZhixueClient", return_value=new_fake) as client_cls:
            self.app.on_auto_login("edge")
            self._wait_idle()
        expected = "刷新成功：已从 Edge 获取新的登录态并保存，平台校验有效。"
        self.assertEqual(self.app.account_feedback_var.get(), expected)
        self.assertEqual(str(self.app.account_feedback_label.cget("style")), "AccountOk.TLabel")
        self.assertIn(expected, self._log())
        ensure.assert_called_once()
        self.assertEqual(self.cfg.token, "opaque-new-token")
        self.assertEqual(self.cfg.uid, "2002")
        self.assertEqual(self.cfg["tlsysSessionId"], "session-new")
        self.assertEqual(self.app._login_verified, "valid")
        self.assertEqual(str(self.app.login_label.cget("text")), "登录态：有效（平台校验通过）")
        client_cls.assert_called_once()
        self.assertEqual(new_fake.calls, 1)

    def test_auto_refresh_failure_is_visible_and_keeps_old_token(self):
        self.cfg["token"] = ""
        self.app.refresh_login_state()
        error = self.gui.chrome_mod.ChromeError("没有找到 Edge 或 Chrome，请手动填写 token")
        with mock.patch.object(self.gui.chrome_mod, "ensure_login", side_effect=error), mock.patch.object(
            self.gui.messagebox, "showerror"
        ) as showerror:
            self.app.on_auto_login("edge")
            self._wait_idle()
        text = self.app.account_feedback_var.get()
        self.assertTrue(text.startswith("刷新失败："))
        self.assertIn("没有找到 Edge 或 Chrome", text)
        self.assertIn("当前登录态没有更改", text)
        self.assertEqual(str(self.app.account_feedback_label.cget("style")), "AccountError.TLabel")
        self.assertEqual(self.cfg.token, "")
        showerror.assert_called_once()
        self.assertIn("刷新登录态失败", self._log())

    def test_auto_refresh_expired_new_token_is_not_saved_as_success(self):
        old_fake = FakeClient(TokenCheck("expired", "已过期", 3001))
        rejected_fake = FakeClient(TokenCheck("expired", "登录态失效", 3001))
        self.app._client = lambda: old_fake
        with mock.patch.object(self.gui.chrome_mod, "ensure_login", return_value=(
            "opaque-rejected", "2002", {"tlsysSessionId": "session-x"}
        )), mock.patch.object(self.gui, "ZhixueClient", return_value=rejected_fake), mock.patch.object(
            self.gui.messagebox, "showerror"
        ) as showerror:
            self.app.on_auto_login("edge")
            self._wait_idle()
        text = self.app.account_feedback_var.get()
        self.assertTrue(text.startswith("刷新失败："))
        self.assertIn("新登录态未被平台接受", text)
        self.assertIn("当前登录态没有更改", text)
        self.assertEqual(self.cfg.token, "opaque-old-token")
        self.assertEqual(self.cfg.uid, "1001")
        self.assertNotEqual(self.cfg["tlsysSessionId"], "session-x")
        self.assertEqual(str(self.app.account_feedback_label.cget("style")), "AccountError.TLabel")
        showerror.assert_called_once()


if __name__ == "__main__":
    unittest.main()
