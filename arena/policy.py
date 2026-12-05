"""赛事开发权限及不可配置的比赛隔离限制。"""
from . import d11_docs
from .errors import require

SUPPORTED = {
    "sdk": "读取赛事与 SDK 说明",
    "files": "读取自己的项目文件",
    "write": "创建和修改自己的 C++ 文件",
    "compile": "截止前请求隔离编译",
    "tests": "截止前运行接口冒烟测试",
    "diagnostics": "读取自己的编译和测试结果",
    "history": "读取自身历史对局摘要及回放编号",
    "docs": "查询批准的本地赛事资料",
}
LOCKED = {
    "shell": ("任意 Shell", "开发环境仅执行平台批准的固定编译与测试命令。"),
    "internet": ("直连外网", "开发工作区和正式比赛沙箱均隔离于任意外网。"),
    "dependencies": ("从外网安装依赖", "使用赛事镜像内置 SDK 与现有标准库。"),
}
UNIMPLEMENTED = {
    "python": ("Python 执行", "尚未提供隔离的开发 Python 工具。"),
    "external_tools": ("供应商外部工具", "尚未接入可信工具执行层。"),
    "benchmark": ("基准 Bot 对局", "目前仅提供接口冒烟及资源检查。"),
    "web_search": ("开发阶段网页搜索", "尚未接入专用搜索代理，可使用本地批准的资料。"),
    "network_allowlist": ("白名单网络请求", "尚未部署受控出站代理。"),
}


def defaults():
    return {key:key not in ("history","docs") for key in SUPPORTED}


def tools(value):
    require(isinstance(value,dict),"工具权限必须是对象")
    require(set(value)<=set(SUPPORTED)|set(LOCKED)|set(UNIMPLEMENTED),"存在未知工具")
    for key in value:
        require(type(value[key]) is bool,"工具权限须为开关")
        if value[key] and key not in SUPPORTED:
            require(False,(LOCKED.get(key) or UNIMPLEMENTED[key])[1])
    result={**defaults(),**{k:v for k,v in value.items() if k in SUPPORTED}}
    require(not result["tests"] or result["compile"],"截止前接口测试需要启用隔离编译")
    return result


def documents(keys,tools):
    require(isinstance(keys,list) and len(keys)<=len(d11_docs.CATALOG) and
            all(isinstance(k,str) and k in d11_docs.CATALOG for k in keys),"请选择已批准的本地资料")
    require(len(keys)==len(set(keys)),"本地资料重复")
    require(not tools["docs"] or bool(keys),"启用资料查询时至少选择一份本地资料")
    return keys


def capabilities():
    return [{"key":k,"label":v,"available":True,"mode":"configurable"} for k,v in SUPPORTED.items()]+[
        {"key":k,"label":label,"available":False,"mode":mode,"reason":reason}
        for items,mode in ((LOCKED,"locked"),(UNIMPLEMENTED,"unimplemented"))
        for k,(label,reason) in items.items()]
