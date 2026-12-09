"""account_profile 直接取裸 JSON（该接口不套 errorCode 信封）。"""

from pathlib import Path

API = Path(__file__).resolve().parent.parent / "zx" / "api.py"
text = API.read_text(encoding="utf-8")

old = """        if self.session_id:
            session = self._session()
            for name, value in (("tlsysSessionId", self.session_id), ("ui", self.uid)):
                if value:
                    session.cookies.set(name, value, domain="www.zhixue.com")
        result = self._www_get("/container/contact/parent/clazzs/") or {}"""
new = """        if not self.session_id:
            raise ZhixueError(
                0,
                "缺少 tlsysSessionId：点「从 Chrome 自动获取」登录后自动补齐",
                "/container/contact/parent/clazzs/",
            )
        session = self._session()
        for name, value in (("tlsysSessionId", self.session_id), ("ui", self.uid)):
            if value:
                session.cookies.set(name, value, domain="www.zhixue.com")
        response = session.get(
            WWW + "/container/contact/parent/clazzs/",
            headers=self._www_headers(),
            timeout=self.timeout,
            verify=False,
        )
        # 这个接口不套 {errorCode, result} 信封，直接返回对象
        result = response.json() if response.text.strip().startswith("{") else {}
        if not isinstance(result, dict):
            result = {}"""

if new.splitlines()[0] in text:
    print("  · 已是新版本，跳过")
else:
    if old not in text:
        raise SystemExit("补丁失败：找不到锚点")
    API.write_text(text.replace(old, new, 1), encoding="utf-8")
    print("  ✓ account_profile 裸 JSON")
