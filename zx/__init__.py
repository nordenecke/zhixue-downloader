"""智学网下载器（新版）内部包。

模块划分：
- ``config``  配置读写（token / uid / 输出设置）
- ``api``     智学网接口客户端（作业、考试、试卷、错题本）
- ``homework``作业解析（沿用原 CLI 的解析逻辑）
- ``htmlmd``  HTML → Markdown 转换（含公式、图片、表格）
- ``export``  JSON / Markdown 导出与图片落盘
- ``chrome``  从本机 Chrome 自动获取登录态（CDP）
- ``gui``     图形界面
"""

__version__ = "3.1.21"
__all__ = ["__version__"]

# 进程一启动就把临时目录修好：部分安全软件会拦未签名 exe 写 %TEMP%，
# 不修的话 tempfile / 子进程（pandoc、chrome）会直接报错。
from .runtime import ensure_writable_temp  # noqa: E402

ensure_writable_temp()
