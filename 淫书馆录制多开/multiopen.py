"""淫书馆录制多开器 —— 启动入口（双击 启动多开器.bat 或 python multiopen.py）。

模块划分（仿 PyAudioRouter）：
    app.py     主窗口与对话框
    theme.py   深/浅色主题、圆角按钮、图标
    audio.py   声卡枚举与按应用路由
    bypass.py  单开限制绕过、影子目录、带补丁启动、窗口识别
    dnd.py     EXE 拖拽进窗口
    store.py   数据目录与配置读写
数据目录：脚本旁边的 数据\（instances.json / audio_map.json / settings.json / instances\...）
"""
import os
import traceback

BASE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "数据")


def _log_error():
    """pythonw 没控制台，启动失败时把堆栈写到 数据\error.log，方便排查。"""
    try:
        os.makedirs(BASE_DIR, exist_ok=True)
        with open(os.path.join(BASE_DIR, "error.log"), "a", encoding="utf-8") as f:
            f.write(traceback.format_exc() + "\n")
    except Exception:
        pass


if __name__ == "__main__":
    try:
        import sys
        from app import main
        # DO 经 bat 转 exe 时会把启动器自身混进参数，剔除后才是游戏路径
        zi_shen_ming = {"multiopen.py", "录制多开.exe", "录制多开开始.exe",
                        "启动.bat", "python.exe", "pythonw.exe"}
        try:
            with open(os.path.join(BASE_DIR, "cli.log"), "a", encoding="utf-8") as f:
                f.write(repr(sys.argv[1:]) + "\n")
        except Exception:
            pass
        youxi_lujing = []
        for can in sys.argv[1:]:
            lu = can.strip('"').strip("'")
            if os.path.basename(lu).lower() in zi_shen_ming:
                continue
            youxi_lujing.append(lu)
        main(youxi_lujing)   # 资源管理器传进来的游戏路径，等同拖拽导入
    except Exception:
        _log_error()
        raise
