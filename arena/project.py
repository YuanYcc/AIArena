"""多文件源码格式。仅普通 UTF-8 C++ 源文件，无脚本、链接或任意路径。"""
import json
import re
from pathlib import PurePosixPath

from .db import canonical, jsonb, store_blob, uid
from .errors import require

MAX_SOURCE = 128 * 1024
MAX_FILES = 32
PATH = re.compile(r"(?:[A-Za-z0-9_-][A-Za-z0-9_.-]*/)*[A-Za-z0-9_-][A-Za-z0-9_.-]*\.(?:cpp|cc|cxx|h|hpp|hh)\Z")
STARTER = {
    "bot.cpp": '#include <arena.hpp>\n#include "strategy.hpp"\n\nint main() { return arena::run(strategy); }\n',
    "strategy.hpp": '#pragma once\n#include <arena.hpp>\n\ninline std::string strategy(const arena::Json&) { return "wait"; }\n',
}
INSTRUCTIONS = """AI Arena 星域争夺开发包。使用 C++20 与 <arena.hpp>，不访问网络或外部文件。
游戏在 9×9 对称地图中进行，两方同步选择 north/south/east/west/wait，采集踏过的晶体。
争抢同格与互换位置会留在原处。晶体耗尽或到达回合数上限后比较积分。
arena::run 接受策略函数。观测 JSON 包含 you（0 或 1）、size、positions（[x,y]）、
scores、crystals（[x,y,value]）及 legal，可直接从 legal 中选动作。编译和检查由平台执行。
返回 JSON 对象 {"files":{"bot.cpp":"完整文本","strategy.hpp":"完整文本"}}，包含希望保留的全部文件。
未返回的旧文件会被删除。只接受 UTF-8 C++ 源码与头文件，不接受构建脚本。
"""


def check(files):
    require(isinstance(files, dict) and 1 <= len(files) <= MAX_FILES and "bot.cpp" in files, "项目必须包含 bot.cpp，最多 32 个文件")
    for name, body in files.items():
        require(isinstance(name, str) and len(name) <= 120 and PATH.fullmatch(name)
                and ".." not in PurePosixPath(name).parts and isinstance(body, str)
                and "\x00" not in body, "项目路径或内容无效")
    paths = set(files)
    require(all(not paths.intersection(str(p) for p in PurePosixPath(name).parents) for name in paths),
            "项目文件与目录重名")
    require(len(canonical(files)) <= MAX_SOURCE, "项目快照超过 128 KiB")
    return files


def response(text):
    return submission(text)[0]


def submission(text):
    require(isinstance(text,str) and len(text.encode()) <= 2*MAX_SOURCE, "供应商输出超限")
    text=text.strip()
    if text.startswith("```") and text.endswith("```"):
        text=text.partition("\n")[2][:-3].strip()
    try:
        document=json.loads(text)
        final=document.get("final",False)
        require(type(final) is bool,"提前提交须为布尔值")
        return check(document["files"]),final
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        require(False,"需要包含完整文件集合的 JSON")


def load(conn, digest):
    return json.loads(conn.execute("SELECT body FROM blob WHERE hash=%s",(digest,)).fetchone()["body"])


def build(conn, entry, digest, *, scope=None, limit=None, tests=True):
    ident=uid()
    conn.execute("INSERT INTO bot_build(id,model_id,version_id,source_hash) VALUES (%s,%s,%s,%s)",
                 (ident,entry["model_id"],entry["version_id"],digest))
    payload={"hash":digest,"project":1,"checks":True}
    if scope is not None:
        payload.update(d1_scope=scope,d1_limit=limit,tests=tests)
    conn.execute("INSERT INTO job(id,kind,target,payload) VALUES (%s,'build',%s,%s)",(uid(),ident,jsonb(payload)))
    return ident


def save(conn, files):
    return store_blob(conn,canonical(check(files)))
