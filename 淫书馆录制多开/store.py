"""store.py — 路径常量与配置读写（instances.json / audio_map.json / settings.json）。"""
import json
import os
import re
import time


_TAG_LETTERS = ("AAA", "BBB", "CCC", "DDD")


def tag_for_name(name):
    """影子目录标识按实例名前缀写死：0001→AAA、0002→BBB、0003→CCC、0004→DDD，
    只由编号决定，永远不撞。不同游戏目录本身隔开，无需再带时间。"""
    prefix = (name or "")[:4]
    if prefix.isdigit():
        n = int(prefix)
        if 1 <= n <= len(_TAG_LETTERS):
            return _TAG_LETTERS[n - 1]
    return prefix or "AAA"

APP_DIR = os.path.dirname(os.path.abspath(__file__))   # 本项目所在目录
BASE_DIR = os.path.join(APP_DIR, "数据")               # 实例数据、配置都放这
CONFIG_PATH = os.path.join(BASE_DIR, "instances.json")
AUDIO_MAP_PATH = os.path.join(BASE_DIR, "audio_map.json")
SETTINGS_PATH = os.path.join(BASE_DIR, "settings.json")
AUDIO_SLOTS = ("0001", "0002", "0003", "0004")

STOPPED, RUNNING, EXITED = "未启动", "运行中", "已退出"


def load_config():
    if not os.path.isfile(CONFIG_PATH):
        return []
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data.get("instances", [])
    except Exception:
        return []


def save_config(instances):
    os.makedirs(BASE_DIR, exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump({"instances": instances}, f, ensure_ascii=False, indent=2)


def slugify(name):
    s = re.sub(r"[^\w\u4e00-\u9fa5-]+", "_", name).strip("_")
    return s or "instance"


def instance_dir(inst):
    """实例隔离目录用短名字：id 前 8 位。旧版 32 位长 id 目录存在就改名迁过来，
    改名失败（被占用）暂时沿用旧目录。"""
    iid = str(inst.get("id") or "")
    short = iid[:8] or iid
    root = os.path.join(BASE_DIR, "instances")
    new = os.path.join(root, short)
    old = os.path.join(root, iid)
    if iid != short and not os.path.isdir(new) and os.path.isdir(old):
        try:
            os.rename(old, new)
        except OSError:
            return old
    return new


def load_audio_map():
    try:
        with open(AUDIO_MAP_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_audio_map(mapping):
    os.makedirs(BASE_DIR, exist_ok=True)
    with open(AUDIO_MAP_PATH, "w", encoding="utf-8") as f:
        json.dump(mapping, f, ensure_ascii=False, indent=2)


SETTINGS_PATH = os.path.join(BASE_DIR, "settings.json")


def load_settings():
    try:
        with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_settings(settings):
    os.makedirs(BASE_DIR, exist_ok=True)
    with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
        json.dump(settings, f, ensure_ascii=False, indent=2)


def audio_slot(inst):
    """实例名开头的 4 位序号（0001_xxx -> 0001）；没有则返回完整名字。"""
    name = inst.get("name", "")
    head = name.split("_", 1)[0]
    return head if re.fullmatch(r"\d{4}", head) else name


# 命令行传路径给已运行的主窗口：每次调用写独立文件，主窗口轮询消费
INBOX_DIR = os.path.join(BASE_DIR, "待导入")
SINGLE_MUTEX = "MultiOpen_淫书馆录制_" + (os.environ.get("USERNAME") or "default")


def enqueue_paths(paths):
    """把命令行收到的路径写进队列文件，原子落盘。"""
    paths = [p for p in (paths or []) if isinstance(p, str) and p]
    if not paths:
        return
    os.makedirs(INBOX_DIR, exist_ok=True)
    name = "路径_%d_%d.json" % (os.getpid(), int(time.time() * 1000000))
    tmp = os.path.join(INBOX_DIR, name + ".tmp")
    dst = os.path.join(INBOX_DIR, name)
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(paths, f, ensure_ascii=False)
        os.replace(tmp, dst)
    except Exception:
        try:
            os.remove(tmp)
        except Exception:
            pass


def take_inbox():
    """主窗口取走队列里所有路径并删除对应文件。"""
    result = []
    try:
        names = os.listdir(INBOX_DIR)
    except Exception:
        return result
    for name in names:
        if not (name.startswith("路径_") and name.endswith(".json")):
            continue
        path = os.path.join(INBOX_DIR, name)
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                result.extend([p for p in data if isinstance(p, str) and p])
            os.remove(path)
        except Exception:
            pass
    return result


