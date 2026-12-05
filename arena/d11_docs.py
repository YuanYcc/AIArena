"""只读赛事资料。执行器仅搜索包内短文本，查询词绝不触发网络或文件访问。"""

CATALOG = {
    "sdk": {"title":"参赛 SDK",
            "text":"C++20 Bot 以 #include <arena.hpp> 加载 SDK。arena::run 接受策略函数，返回 north/south/east/west/wait。观察字段包括 you、size、positions、scores、crystals 和 legal。应优先使用 legal 核对动作。"},
    "protocol": {"title":"裁判通信协议",
                 "text":"每次对局先发送 hello，Bot 回复 ready。每回合由裁判发出观察请求，Bot 回传与请求编号匹配的 action，结束时收到 end。官方 SDK 接管消息读取、编码和回复；调试日志使用 stderr。"},
    "map": {"title":"星域争夺地图与计分",
            "text":"地图大小 9×9，两方同时移动并采集踏过的晶体。相撞或交换位置时双方留在原处。四向移动不得越界，比赛结束比较累计晶体分。"},
}


def bundle(keys,*,multi=False):
    return [{**CATALOG[key],"text":"地图大小 13×13，所有参赛者同步移动并采集晶体。冲突、相向交换和被阻塞时会留在原地。团队累计成员得分，观察中提供队伍和队友编号。"}
            if multi and key=="map" else CATALOG[key] for key in keys]


def search(documents,query):
    if not isinstance(query,str) or not 1<=len(query.strip())<=80:
        return []
    words=query.casefold().split()
    return [doc for doc in documents if any(
        word in (doc["title"]+" "+doc["text"]).casefold() for word in words)][:3]
