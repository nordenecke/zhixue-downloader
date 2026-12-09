"""让 account_profile 用配置里的 tlsysSessionId+ui 作为会话 cookie。"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
API = ROOT / "zx" / "api.py"
GUI = ROOT / "zx" / "gui.py"
CLI = ROOT / "zhixue_downloader.py"


def sub(text, old, new, tag):
    if old not in text:
        if new in text:
            print(f"  · {tag} 已是新版本，跳过")
            return text
        raise SystemExit(f"补丁失败（{tag}）")
    print(f"  ✓ {tag}")
    return text.replace(old, new, 1)


api = API.read_text(encoding="utf-8")
api = sub(
    api,
    """        retries: int = 2,
        log=None,
    ):
        self.token = (token or "").strip()
        self.uid = str(uid or "").strip()""",
    """        retries: int = 2,
        log=None,
        session_id: str = "",
    ):
        self.token = (token or "").strip()
        self.uid = str(uid or "").strip()
        # 少数「容器类」接口只认网页会话 cookie，不认 XToken
        self.session_id = (session_id or "").strip()""",
    "api.__init__ session_id",
)

api = sub(
    api,
    '''        result = self._www_get("/container/contact/parent/clazzs/") or {}''',
    '''        if self.session_id:
            session = self._session()
            for name, value in (("tlsysSessionId", self.session_id), ("ui", self.uid)):
                if value:
                    session.cookies.set(name, value, domain="www.zhixue.com")
        result = self._www_get("/container/contact/parent/clazzs/") or {}''',
    "api.account_profile cookies",
)
API.write_text(api, encoding="utf-8")

gui = GUI.read_text(encoding="utf-8")
gui = sub(
    gui,
    "self.client = ZhixueClient(self.config_data.token, self.config_data.uid, log=self.log)",
    "self.client = ZhixueClient(\n"
    "                self.config_data.token,\n"
    "                self.config_data.uid,\n"
    "                log=self.log,\n"
    "                session_id=str(self.config_data.get(\"tlsysSessionId\") or \"\"),\n"
    "            )",
    "gui 传 session_id",
)
GUI.write_text(gui, encoding="utf-8")

cli = CLI.read_text(encoding="utf-8")
cli = sub(
    cli,
    'return ZhixueClient(cfg.token, cfg.uid, log=lambda msg: print(f"  · {msg}"))',
    "return ZhixueClient(\n"
    '        cfg.token, cfg.uid, log=lambda msg: print(f"  · {msg}"),\n'
    '        session_id=str(cfg.get("tlsysSessionId") or ""),\n'
    "    )",
    "cli 传 session_id",
)
CLI.write_text(cli, encoding="utf-8")
print("完成")
