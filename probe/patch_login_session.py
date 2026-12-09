"""①ensure_login 可回传 cookie ②考试类型补中文 ③年级从考试名兜底。"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHROME = ROOT / "zx" / "chrome.py"
GUI = ROOT / "zx" / "gui.py"


def sub(path: Path, old: str, new: str, tag: str) -> None:
    text = path.read_text(encoding="utf-8")
    if new.splitlines()[0] in text and old not in text:
        print(f"  · {tag} 已打过，跳过")
        return
    if old not in text:
        raise SystemExit(f"补丁失败（{tag}）：找不到锚点")
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    print(f"  ✓ {tag}")


# ---------------------------------------------------------------- chrome.py
sub(
    CHROME,
    '''def _try_existing_login(profile: Path, log: Callable[[str], None]) -> Optional[Tuple[str, str]]:''',
    '''def _try_existing_login(
    profile: Path, log: Callable[[str], None], return_cookies: bool = False
):''',
    "chrome._try_existing_login 签名",
)
sub(
    CHROME,
    '''        log(f"复用已登录会话：{user.get('name') or user.get('id')}")
        token, uid = cookies_to_token(cookies)
        return token, str(user.get("id") or uid)''',
    '''        log(f"复用已登录会话：{user.get('name') or user.get('id')}")
        token, uid = cookies_to_token(cookies)
        if return_cookies:
            return token, str(user.get("id") or uid), cookies
        return token, str(user.get("id") or uid)''',
    "chrome 复用分支回传 cookie",
)
sub(
    CHROME,
    '''    should_stop: Optional[Callable[[], bool]] = None,
    reuse_session: bool = True,
) -> Tuple[str, str]:''',
    '''    should_stop: Optional[Callable[[], bool]] = None,
    reuse_session: bool = True,
    return_cookies: bool = False,
) -> Any:''',
    "chrome.ensure_login 签名",
)
sub(
    CHROME,
    '''    if reuse_session:
        cached = _try_existing_login(profile, log)
        if cached:
            return cached''',
    '''    if reuse_session:
        cached = _try_existing_login(profile, log, return_cookies=return_cookies)
        if cached:
            return cached''',
    "chrome 复用调用",
)
sub(
    CHROME,
    '''                    log("token 获取成功")
                    return token, str(user.get("id") or uid)''',
    '''                    log("token 获取成功")
                    if return_cookies:
                        return token, str(user.get("id") or uid), cookies
                    return token, str(user.get("id") or uid)''',
    "chrome 等待分支回传 cookie",
)

# ------------------------------------------------------------------- gui.py
sub(
    GUI,
    '''    "midExam": "期中",
    "midtermExam": "期中",
    "finalExam": "期末",''',
    '''    "midExam": "期中",
    "midtermExam": "期中",
    "terminalExam": "期末",
    "unifiedExam": "统考",
    "jointExam": "联考",
    "finalExam": "期末",''',
    "考试类型中文补全",
)
sub(
    GUI,
    '''def exam_type_label(exam: Dict[str, Any]) -> str:''',
    '''GRADE_PATTERN = re.compile(r"((?:高|初)[一二三]|小学[一二三四五六])年级")


def grade_from_exam_name(name: str) -> str:
    """接不到学校画像时，从「2027届高三年级…」这类考试名里兜底取年级。"""
    found = GRADE_PATTERN.search(name or "")
    if not found:
        return "未知年级"
    text = found.group(1)
    return text if text.endswith("年级") else f"{text}年级"


def exam_type_label(exam: Dict[str, Any]) -> str:''',
    "年级兜底函数",
)
sub(
    GUI,
    '''    def paper_grade_value(self, exam: Dict[str, Any]) -> str:
        """年级：优先用账号画像里的年级（App 里的「年级」维度）。"""
        return str(self.profile.get("gradeName") or "未知年级")''',
    '''    def paper_grade_value(self, exam: Dict[str, Any]) -> str:
        """年级：优先账号画像，其次从考试名兜底（「高三年级」这类）。"""
        profile_grade = str(self.profile.get("gradeName") or "").strip()
        if profile_grade:
            return profile_grade
        return grade_from_exam_name(str(exam.get("examName") or ""))''',
    "年级取值兜底",
)
sub(
    GUI,
    '''            token, uid = chrome_mod.ensure_login(
                profile,
                log=self.log,
                wait_seconds=600,
                should_stop=self._cancel.is_set,
            )
            self._queue.put(("login", (token, uid)))''',
    '''            token, uid, cookies = chrome_mod.ensure_login(
                profile,
                log=self.log,
                wait_seconds=600,
                should_stop=self._cancel.is_set,
                return_cookies=True,
            )
            self._queue.put(
                ("login", (token, uid, str(cookies.get("tlsysSessionId") or "")))
            )''',
    "登录回传 tlsysSessionId",
)
sub(
    GUI,
    '''                elif kind == "login":
                    token, uid = payload
                    self._apply_token(token, uid)''',
    '''                elif kind == "login":
                    token, uid, session_id = (list(payload) + ["", ""])[:3]
                    self._apply_token(token, uid, session_id)''',
    "登录队列解包",
)
sub(
    GUI,
    '''    def _apply_token(self, token: str, uid: str = "") -> None:
        self.config_data.token = token
        if uid:
            self.config_data["uid"] = uid.strip()''',
    '''    def _apply_token(self, token: str, uid: str = "", session_id: str = "") -> None:
        self.config_data.token = token
        if uid:
            self.config_data["uid"] = uid.strip()
        if session_id:
            self.config_data["tlsysSessionId"] = session_id.strip()''',
    "_apply_token 存会话",
)
print("完成")
